"""Historical Skill references and call evidence, without consulting live versions."""
from collections import Counter, defaultdict
from collections.abc import Mapping

# Portable clients encode unknown versions explicitly; keep the older
# MA/Langfuse matching rules for sources that did not provide that field.


def _object(value):
    return value if isinstance(value, Mapping) else {}


def _items(value):
    return value if isinstance(value, list) else []


def _text(value):
    return value.strip() if isinstance(value, str) else ""


def _name(value):
    return _text(value) if isinstance(value, str) else _text(
        _object(value).get("name") or _object(value).get("skill_name"))


def _version(value):
    if isinstance(value, bool):
        return None
    raw = str(value) if isinstance(value, int) else _text(value)
    return raw if raw.isascii() and raw.isdigit() and raw.strip("0") else None


def turn_records(turn):
    """Visit the main interaction and each nested Agent thread in source order."""
    stack = [turn]
    while stack:
        record = stack.pop()
        if isinstance(record, Mapping):
            yield record
            stack.extend(reversed(_items(record.get("agent_threads"))))


def observed_skill_refs(turn):
    """Configured catalogs never establish use. Older tool events omitted the used flag."""
    for raw in _items(turn.get("skill_refs")):
        ref = _object(raw)
        if ref.get("source") == "configured" or ref.get("used") is False:
            continue
        if ref.get("used") is True or ref.get("source") in {"skill-tool", "tool-path"}:
            yield ref


def used_skill_names(session, *, resolve_ids=True):
    """Ordered, explicit use shared by Session lists, analysis and evolution."""
    names = dict.fromkeys(filter(None, map(_name, _items(session.get("used_skills")))))
    id_only = set()
    for turn in _items(session.get("turns")):
        for item in turn_records(turn):
            for field in ("used_skills", "read_skills", "modified_skills"):
                for value in _items(item.get(field)):
                    if name := _name(value):
                        names[name] = None
            for ref in observed_skill_refs(item):
                if name := _name(ref):
                    names[name] = None
                elif sid := _text(ref.get("skill_id")):
                    id_only.add(sid)
            usage = _object(item.get("context_usage"))
            if usage.get("verified") is True:
                for raw in _items(usage.get("skill_refs")):
                    ref = _object(raw)
                    if ref.get("scope") == "team_skills":
                        name = _text(ref.get("qualified_skill_id") or ref.get("skill_name")).removeprefix("team:")
                        if name:
                            names[name] = None
    # Console projection already resolves these IDs as part of its version lookup.
    if resolve_ids and id_only:
        for row in session_skill_versions(session):
            if row["usage"] == "used" and row["skill_id"] in id_only and row["name"] != row["skill_id"]:
                names[row["name"]] = None
    return list(names)


def snapshot_skill_ids(session):
    graph = _object(_object(session.get("runtime")).get("agent_graph"))
    return sorted({
        _text(ref.get("skill_id"))
        for agent in _object(graph.get("agents")).values()
        for ref in _items(_object(agent).get("skills"))
        if isinstance(ref, Mapping) and _text(ref.get("skill_id"))
    })


def session_skill_versions(session, skill_names=None, *, meta=None):
    """Project the archived graph and evidence; ambiguous callers stay explicit."""
    names = skill_names or {}
    graph = _object(_object(session.get("runtime")).get("agent_graph"))
    agents = _object(graph.get("agents"))
    root = _text(graph.get("entry_agent_id"))
    rows, keys = [], set()
    by_id, by_name = defaultdict(list), defaultdict(list)
    agent_names = Counter()
    for ident, raw_agent in agents.items():
        agent = _object(raw_agent)
        agent_name = _text(agent.get("name")) or str(ident)
        agent_names[agent_name] += 1
        for ref in _items(agent.get("skills")):
            ref = _object(ref)
            sid = _text(ref.get("skill_id"))
            if not sid:
                continue
            version = _version(ref.get("version"))
            key = (str(ident), sid, version)
            if key in keys:
                continue
            row = {
                "name": _name(ref) or _text(names.get(sid)) or sid,
                "skill_id": sid, "version": version,
                "agent_id": str(ident), "agent_name": agent_name,
                "agent_role": "main" if str(ident) == root else "member" if root else "unknown",
                "agent_version": _version(agent.get("version")),
                "usage": "configured",
                "unknown_reason": "" if version else "会话引用未记录固定版本",
                "event_ids": [],
            }
            keys.add(key)
            rows.append(row)
            for caller in {"", str(ident)}:
                by_id[sid, caller].append(row)
                by_name[row["name"], caller].append(row)

    contexts = []
    for raw_turn in _items(session.get("turns")):
        turn = _object(raw_turn)
        # Local threads name their caller by ID. Without a distinct main
        # identity, an identically installed team Skill would match two agents.
        context = {"agent_id": root} if root and _object(session.get("runtime_context")).get("client_source_id") else {}
        contexts.extend((record, context if record is turn else record) for record in turn_records(turn))
    evidence, aggregates = {}, []
    direct_names = set()
    local_client = bool(_object(session.get("runtime_context")).get("client_source_id"))
    portable = local_client and _object(session.get("runtime")).get("type") != "hermes-agent"
    for position, (turn, context) in enumerate(contexts):
        for ref in observed_skill_refs(turn):
            name, sid = _name(ref), _text(ref.get("skill_id"))
            if not name and not sid:
                continue
            event_id = _text(ref.get("event_id"))
            thread_id = _text(ref.get("session_thread_id") or context.get("session_thread_id"))
            agent_id = _text(ref.get("agent_id") or context.get("agent_id"))
            agent_name = _text(ref.get("agent_name") or context.get("agent_name"))
            # Native call IDs are scoped to a turn. Portable runtimes may
            # reuse them in later turns even when the Skill version changed.
            scope = (thread_id or position) if portable else thread_id
            key = (event_id, name, sid, scope)
            value = {"name": name, "skill_id": sid, "agent_id": agent_id,
                     "agent_name": agent_name, "event_id": event_id, "thread_id": thread_id}
            if "version" in ref:
                value["version"] = _version(ref.get("version"))
            prior = evidence.get(key)
            # Parent projections repeat child calls; retain the strongest
            # archived caller identity rather than counting the call twice.
            if prior is None or (bool(agent_id), bool(agent_name)) > (
                    bool(prior["agent_id"]), bool(prior["agent_name"])):
                evidence[key] = value
            if name:
                direct_names.add(name)
        for field in ("used_skills", "read_skills", "modified_skills"):
            aggregates.extend({
                "name": _name(value), "skill_id": "", "agent_id": _text(context.get("agent_id")),
                "agent_name": _text(context.get("agent_name")), "event_id": "", "thread_id": "",
            } for value in _items(turn.get(field)) if _name(value))
    for value in [*_items(session.get("used_skills")), *_items(_object(meta).get("used_skills"))]:
        if _name(value):
            aggregates.append({"name": _name(value), "skill_id": "", "agent_id": "", "agent_name": "",
                               "event_id": "", "thread_id": ""})
    calls = [*evidence.values(), *(value for value in aggregates if value["name"] not in direct_names)]
    unknown = {}
    for call in calls:
        ambiguous_agent = False
        # Direct observations without a team ID are local Skills, not proof of
        # use of a same-named team bundle in the configured catalog.
        caller = call["agent_id"]
        if call["skill_id"]:
            candidates = by_id.get((call["skill_id"], caller), ())
        elif local_client and call["event_id"]:
            candidates = ()
        else:
            candidates = by_name.get((call["name"], caller), ())
        if "version" in call:
            candidates = [row for row in candidates if row["version"] == call["version"]]
        if not caller and call["agent_name"]:
            ambiguous_agent = agent_names[call["agent_name"]] > 1
            candidates = [] if ambiguous_agent else [r for r in candidates if r["agent_name"] == call["agent_name"]]
        if len(candidates) == 1:
            row = candidates[0]
            row["usage"] = "used"
            if call["event_id"] and call["event_id"] not in row["event_ids"]:
                row["event_ids"].append(call["event_id"])
            continue
        key = (call["name"], call["skill_id"], call["agent_id"], call["agent_name"], call.get("version"))
        if key not in unknown:
            caller = call["agent_id"] if call["agent_id"] in agents else ""
            profile = _object(agents.get(caller))
            unknown[key] = {
                "name": call["name"] or call["skill_id"], "skill_id": call["skill_id"] or None,
                "version": None, "agent_id": call["agent_id"] or None,
                "agent_name": call["agent_name"] or _text(profile.get("name")) or "调用 Agent 未确认",
                "agent_role": "main" if caller and caller == root else "member" if root and caller else "unknown",
                "agent_version": _version(profile.get("version")), "usage": "used",
                "unknown_reason": "存在多个同名 Agent，调用归属无法确认" if ambiguous_agent else
                                  "调用记录无法唯一对应会话中的 Skill 引用" if candidates else
                                  "实际调用未核实版本" if "version" in call and call["version"] is None else
                                  "会话快照中缺少对应的 Skill 引用",
                "event_ids": [],
            }
        if call["event_id"] and call["event_id"] not in unknown[key]["event_ids"]:
            unknown[key]["event_ids"].append(call["event_id"])
    return [*rows, *unknown.values()]
