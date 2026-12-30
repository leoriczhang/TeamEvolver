"""Confirmed MA evidence ranges, frozen in the accepted evolution command."""
from collections import defaultdict
from datetime import datetime, timezone

from session_ingestion.queries import SessionQueries
from team_skills.config import evidence_thresholds
from team_skills.evolution.session_processing import evidence_user


def validate_ranges(value):
    if not isinstance(value, list) or len(value) > 200:
        raise ValueError("ma_evidence_ranges must be an array with at most 200 entries")
    rows, seen, names = [], set(), set()
    for rule in value:
        required = {"connection_id", "skill_id", "skill_name"}
        if (not isinstance(rule, dict) or not required <= rule.keys()
                or rule.keys() - (required | {"min_version", "since"})
                or any(not isinstance(rule[k], str) or not rule[k].strip() or len(rule[k]) > 200 for k in required)):
            raise ValueError("each range requires connection_id, skill_id and skill_name")
        key = (rule["connection_id"], rule["skill_id"])
        name_key = rule["connection_id"], rule["skill_name"]
        if key in seen or name_key in names:
            raise ValueError("duplicate MA evidence range")
        seen.add(key)
        names.add(name_key)
        floor, since = rule.get("min_version"), rule.get("since")
        if floor is None and since is None:
            raise ValueError("specify min_version, since, or both")
        if floor is not None and (type(floor) is not int or floor < 1):
            raise ValueError("min_version must be a positive integer")
        row = dict(rule)
        if since is not None:
            try:
                stamp = datetime.fromisoformat(since)
                if stamp.utcoffset() is None:
                    raise ValueError
                row["since"] = stamp.astimezone(timezone.utc).isoformat()
            except (TypeError, ValueError, OverflowError):
                raise ValueError("since requires an ISO timestamp with timezone") from None
        rows.append(row)
    return rows


def matches(row, rule):
    meta = row["meta"]
    if row["decision"] != "valuable" or meta.get("ma_connection_id") != rule["connection_id"]:
        return False
    if since := rule.get("since"):
        stamp = row["business_time"]
        if isinstance(stamp, str):
            stamp = datetime.fromisoformat(stamp)
        if stamp is None or stamp < datetime.fromisoformat(since):
            return False
    floor = rule.get("min_version")
    for ref in meta.get("used_skill_versions") or ():
        if ref.get("skill_id") != rule["skill_id"]:
            continue
        version = str(ref.get("version") or "")
        if floor is None or (version.isascii() and version.isdigit() and int(version) >= floor):
            return True
    return False


def manual_reprocess(payload):
    # Older retries unconditionally set reprocess, even for scheduled work.
    return (payload.get("reprocess") is True and not payload.get("history_recall")
            and (not payload.get("retry_round") or payload.get("manual_retry") is True))


class _GroupEvidence:
    """Keep only witnesses to the thresholds, even across many pages of the same user."""

    def __init__(self, sessions, users, limit):
        self.sessions, self.users, self.limit = sessions, users, limit
        self.parents, self.people, self.anonymous = {}, {}, {}
        # With a tight limit some rows must satisfy both distinctness constraints.
        self.overlap = max(0, sessions + users - limit)
        self.edges, self.degrees = defaultdict(dict), defaultdict(int)

    def add(self, identity, user, ma, entry):
        if len(self.parents) < self.sessions:
            self.parents.setdefault(identity, entry)
        if not user and ma and self.limit >= 2:
            self.anonymous.setdefault(identity, entry)
            if len(self.anonymous) >= max(2, self.sessions):
                return list(self.anonymous.values())
        if self.users > self.limit:
            return None
        if user and len(self.people) < self.users:
            self.people.setdefault(user, (identity, entry))
        if user and self.overlap > 1:
            # More than k neighbours cannot be needed to find a matching of size k.
            if (self.degrees.get(identity, 0) < self.overlap and len(self.edges[user]) < self.overlap
                    and identity not in self.edges[user]):
                self.edges[user][identity] = entry
                self.degrees[identity] += 1
        if len(self.parents) < self.sessions or len(self.people) < self.users:
            return None
        picked = {}
        if self.overlap > 1:
            def match(person, visited):
                for parent, row in self.edges[person].items():
                    if parent in visited:
                        continue
                    visited.add(parent)
                    if parent not in picked or match(picked[parent][0], visited):
                        picked[parent] = person, row
                        return True
                return False

            for person in self.edges:
                if match(person, set()) and len(picked) == self.overlap:
                    break
            if len(picked) < self.overlap:
                return None
        people = {person for person, _ in picked.values()}
        parents = set(picked)
        rows = [row for _, row in picked.values()]
        for person, (parent, row) in self.people.items():
            if len(people) >= self.users:
                break
            if person not in people:
                people.add(person)
                parents.add(parent)
                rows.append(row)
        for parent, row in self.parents.items():
            if len(parents) >= self.sessions:
                break
            if parent not in parents:
                parents.add(parent)
                rows.append(row)
        return rows


async def range_inputs(conn, repo, tx, payload, *, scheduling=False, preview=False):
    """Filter before the batch limit. Never admit a different Skill from a recovered Session."""
    rules = payload["config"].get("ma_evidence_ranges") or []
    by_connection = {}
    for rule in rules:
        by_connection.setdefault(rule["connection_id"], []).append(rule)
    configured_names = {r["skill_name"] for r in rules}
    connection_scope = payload.get("connection_id")
    limit = min(200, max(1, int(payload["config"]["evolution_max_sessions"])))
    accepted = datetime.fromisoformat(payload["accepted_at"])
    ids = payload.get("session_ids") or None
    explicit = bool(ids and (manual_reprocess(payload) or payload.get("history_recall")))
    selected, cursor, chosen = [], None, {}
    eligible = batch = 0
    min_sessions, min_users = evidence_thresholds(payload["config"])
    groups = defaultdict(lambda: _GroupEvidence(min_sessions, min_users, limit))
    seek_group = ((scheduling or bool(rules)) and not ids and not preview
                  and min_sessions <= limit and (limit >= 2 or min_users <= limit))
    ready = None
    while preview or len(selected) < limit or (seek_group and not ready):
        page = await SessionQueries(tx).evolution_page(
            conn, session_ids=ids, after=cursor, limit=200, include_skipped=True,
            with_scope_meta=bool(rules or scheduling), connection_id=connection_scope or None,
        )
        if not page:
            break
        consumed = await repo.consumed(conn, page)
        recoverable = await repo.range_recoverable(conn, page, rules) if rules and consumed else set()
        processed = await repo.range_receipts(conn, page) if rules and not explicit else set()
        for row in page:
            if row["ingested_at"] > accepted:
                break
            meta = row.get("meta") or {}
            key = row["session_id"], row["content_hash"]
            connection = meta.get("ma_connection_id")
            item = {k: v.isoformat() if isinstance(v, datetime) else v for k, v in row.items()
                    if k not in {"meta", "decision"}}
            if rules:
                item.update(ma_parent_session_id=meta.get("ma_parent_session_id"),
                            user_attribution=meta.get("user_attribution"), ma_connection_id=connection)
            if connection in by_connection:
                configured = by_connection[connection]
                matched = [r for r in configured if matches(row, r)
                           and (not payload.get("target_skill") or payload["target_skill"] == r["skill_name"])
                           and (*key, connection, r["skill_id"]) not in processed
                           and (explicit or key not in consumed or (*key, r["skill_name"]) in recoverable)]
                used = set(row["meta"].get("used_skills") or ())
                used.update(ref["name"] for ref in row["meta"].get("used_skill_versions") or () if ref.get("name"))
                others = used - {r["skill_name"] for r in configured}
                if key in consumed and not explicit:
                    others.clear()
                if not matched and not others and (used or key in consumed or payload.get("target_skill")):
                    continue
                item["ma_evidence_ranges"] = matched
                item["range_facts"] = {"ma_connection_id": connection, "decision": row["decision"],
                                       "used_skill_versions": row["meta"].get("used_skill_versions") or []}
                item["other_skills"] = sorted(others)
            elif not explicit and key in consumed:
                continue
            # Branch keys are logical names. Reserve each relevant name for exactly one source
            # connection per cycle, including legacy sources that share a configured name.
            names = ({r["skill_name"] for r in item["ma_evidence_ranges"]} | set(item["other_skills"])
                     if "ma_evidence_ranges" in item else set(meta.get("used_skills") or ()))
            relevant = names & configured_names
            eligible += 1
            if preview and batch >= limit:
                continue
            if any(chosen.get(name, connection) != connection for name in relevant):
                continue
            chosen.update(dict.fromkeys(relevant, connection))
            if preview:
                batch += 1
                continue
            if connection and relevant:
                item["range_connections"] = dict.fromkeys(sorted(relevant), connection)
            entry = (eligible, item)
            if len(selected) < limit:
                selected.append(entry)
            if seek_group and not ready:
                parent = connection, meta.get("ma_parent_session_id")
                identity = parent if all(parent) else (
                    key[0] if key[0].startswith("conversation_") else meta.get("client_source_id") or key[0])
                user = evidence_user(row.get("user_id"), {"meta": meta})
                for name in sorted(names) or [None]:
                    ready = groups[connection, name].add(identity, user, all(parent), entry)
                    if ready:
                        if scheduling:
                            return True
                        break
            if len(selected) == limit and (not seek_group or ready):
                break
        if len(page) < 200 or page[-1]["ingested_at"] > accepted:
            break
        cursor = page[-1]["ingested_at"], page[-1]["session_id"]
    if preview:
        return {"eligible": eligible, "limit": limit, "batch": batch, "remaining": eligible - batch,
                "mode": payload["config"].get("evolution_trigger_mode", "manual")}
    if scheduling:
        return False
    if ready:
        # Reserve the qualifying rows, then fill in original ingestion order.
        reserved = dict(ready)
        for index, item in selected:
            if len(reserved) == limit:
                break
            reserved[index] = item
        selected = sorted(reserved.items())
    return [item for _, item in selected]


async def freeze_inputs(task, services, payload, repo):
    """Freeze the input set once; resume uses exactly the same Session hashes."""
    async with services.tx.tenant_tx(task.tenant_id) as conn:
        saved = await repo.branch(conn, task.task_id, "__inputs__")
    if saved is not None:
        return saved["sessions"]
    async with services.tx.tenant_tx(task.tenant_id) as conn:
        if payload.get("history_recall"):
            from .consumed_history import recalled_inputs
            selected = await recalled_inputs(conn, repo, services.tx, payload)
        else:
            selected = await range_inputs(conn, repo, services.tx, payload)
        await services.tasks.require_current(conn, task)
        await repo.save_branch(
            conn, tenant_id=task.tenant_id, command_id=task.task_id, key="__inputs__",
            session_ids=[s["session_id"] for s in selected], result={"sessions": selected},
        )
    return selected
