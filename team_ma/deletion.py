"""Cascade removal of one MA connection together with its Session outputs.

Deleting a paused connection also removes every Session collected through it
and the TE artifacts derived from those Sessions: evidence, experience and
evolution history, Candidates, Datasets, Replay records and workbench usage.
Skill definitions themselves (native cloud Skills or the team library) stay
untouched.
"""

from __future__ import annotations

import hashlib
import json

from .repository import delete_connection_records

BATCH = 200


async def _delete_values(conn, schema, table, column, values, batch=BATCH):
    unique = list(dict.fromkeys(str(value) for value in values if value))
    for start in range(0, len(unique), batch):
        await conn.execute(
            f"DELETE FROM {schema}.{table} WHERE {column} = ANY($1::text[])",
            unique[start:start + batch],
        )


async def _delete_overlap(conn, schema, table, column, values, batch=BATCH):
    unique = list(dict.fromkeys(str(value) for value in values if value))
    for start in range(0, len(unique), batch):
        await conn.execute(
            f"DELETE FROM {schema}.{table} WHERE {column} && $1::text[]",
            unique[start:start + batch],
        )


def _json(value):
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return {}
    return value if isinstance(value, dict) else {}


async def _candidate_ids(conn, schema, connection_id, session_ids):
    rows = await conn.fetch(
        f"SELECT candidate_id, detail, validate_task_id FROM {schema}.skill_candidates")
    deleted: set[str] = set(session_ids)
    candidates, validate_runs = [], []
    for row in rows:
        detail = _json(row["detail"])
        sources = set(detail.get("session_ids") or ())
        provenance = detail.get("execution_provenance") or []
        connections = {p.get("connection_id") for p in provenance
                       if isinstance(p, dict) and p.get("connection_id")}
        baseline = (detail.get("baseline_identity") or {}).get("connection_id") or ""
        if (sources & deleted) or (
            not sources and connection_id in (connections | ({baseline} if baseline else set()))
        ):
            candidates.append(row["candidate_id"])
            if row["validate_task_id"]:
                validate_runs.append(row["validate_task_id"])
    return candidates, validate_runs


async def _dataset_ids(conn, schema, candidate_ids, session_ids):
    rows = await conn.fetch(
        f"""
        SELECT DISTINCT d.dataset_id
        FROM {schema}.datasets d
        JOIN {schema}.dataset_revisions r USING (tenant_id, dataset_id)
        WHERE r.revision = d.revision AND NOT d.deleted AND (
            r.document->'source'->>'candidate_id' = ANY($1::text[])
            OR EXISTS (
                SELECT 1 FROM jsonb_array_elements(COALESCE(r.document->'cases', '[]'::jsonb)) c
                WHERE c->'provenance'->>'session_id' = ANY($2::text[])
            )
            OR EXISTS (
                SELECT 1 FROM {schema}.dataset_cases dc
                WHERE dc.tenant_id = d.tenant_id AND dc.dataset_id = d.dataset_id
                  AND dc.revision = r.revision
                  AND dc.payload->'provenance'->>'session_id' = ANY($2::text[])
            )
        )
        """,
        candidate_ids, session_ids,
    )
    return [row["dataset_id"] for row in rows]


async def _skill_replay_runs(conn, schema, candidate_ids, dataset_ids, validate_runs):
    rows = await conn.fetch(f"SELECT run_id, dataset_id FROM {schema}.skill_replay_runs")
    candidates, datasets = set(candidate_ids), set(dataset_ids)
    run_ids = {
        row["run_id"] for row in rows
        if row["dataset_id"] in datasets
        or row["run_id"] in validate_runs
        or (row["run_id"].startswith("evaluate:")
            and row["run_id"][len("evaluate:"):].rsplit(":r", 1)[0] in candidates)
    }
    pending = [row["run_id"] for row in rows if row["run_id"] not in run_ids
               and not row["run_id"].startswith("evaluate:")]
    if pending and candidate_ids:
        matched = await conn.fetch(
            f"SELECT run_id FROM {schema}.skill_replay_runs "
            "WHERE run_id = ANY($1::text[]) AND input->'job'->>'job_id' = ANY($2::text[])",
            pending, candidate_ids,
        )
        run_ids.update(row["run_id"] for row in matched)
    return list(run_ids)


async def _experience_command_ids(conn, schema, connection_id, session_ids):
    rows = await conn.fetch(
        f"SELECT command_id, payload FROM {schema}.skill_commands WHERE kind = 'skill.experience'")
    deleted = set(session_ids)
    matched = []
    for row in rows:
        payload = _json(row["payload"])
        sources = {source.get("session_id") for source in payload.get("sources") or []
                   if isinstance(source, dict)}
        if payload.get("connection_id") == connection_id or sources & deleted:
            matched.append(row["command_id"])
    return matched


async def _delete_storage_objects(conn, schema, tenant_id, ingestion_ids):
    keys = [f"ingest/{tenant_id}/{ident}.json" for ident in ingestion_ids]
    for start in range(0, len(ingestion_ids), 100):
        prefixes = [
            f"session/{hashlib.sha256(ident.encode()).hexdigest()}/%"
            for ident in ingestion_ids[start:start + 100]
        ]
        rows = await conn.fetch(
            f"SELECT key FROM {schema}.storage_objects WHERE key LIKE ANY($1::text[])", prefixes)
        keys.extend(row["key"] for row in rows)
    unique = list(dict.fromkeys(keys))
    for start in range(0, len(unique), 100):
        await conn.execute(
            f"DELETE FROM {schema}.storage_objects WHERE key = ANY($1::text[])",
            unique[start:start + 100],
        )


async def _orphan_ingestion_ids(conn, schema, connection_id):
    """Ingestions skipped before a Session row existed still store the connection id."""
    rows = await conn.fetch(
        f"SELECT i.ingestion_id, i.payload_ref FROM {schema}.ingestions i "
        f"LEFT JOIN {schema}.sessions s ON s.tenant_id = i.tenant_id AND s.ingestion_id = i.ingestion_id "
        "WHERE s.session_id IS NULL AND i.payload_ref <> ''")
    matched = []
    ids = [row["ingestion_id"] for row in rows]
    refs = {row["ingestion_id"]: row["payload_ref"] for row in rows}
    for start in range(0, len(ids), 100):
        batch = ids[start:start + 100]
        keys = [refs[ident] for ident in batch]
        objects = await conn.fetch(
            f"SELECT key, content FROM {schema}.storage_objects WHERE key = ANY($1::text[])", keys)
        contents = {row["key"]: row["content"] for row in objects}
        for ident in batch:
            raw = contents.get(refs[ident])
            if not raw:
                continue
            try:
                outer = json.loads(bytes(raw))
            except (TypeError, ValueError):
                continue
            session = outer.get("session") if isinstance(outer, dict) else None
            if not isinstance(session, dict):
                continue
            runtime = session.get("runtime") or {}
            meta = session.get("meta") or {}
            if (runtime.get("connection_id") == connection_id
                    or meta.get("ma_connection_id") == connection_id):
                matched.append(ident)
    return matched


async def delete_connection_data(conn, *, schema, tenant_id, connection_id, keep_task_id=""):
    """Delete a connection's Sessions and all TE artifacts derived from them."""
    session_rows = await conn.fetch(
        f"SELECT session_id, ingestion_id, content_hash, meta FROM {schema}.sessions "
        "WHERE meta->>'ma_connection_id' = $1", connection_id)
    session_ids = [row["session_id"] for row in session_rows]
    ingestion_ids = list(dict.fromkeys(
        [row["ingestion_id"] for row in session_rows if row["ingestion_id"]]
        + await _orphan_ingestion_ids(conn, schema, connection_id)))
    content_hashes = [row["content_hash"] for row in session_rows if row["content_hash"]]
    parent_ids = []
    for row in session_rows:
        meta = _json(row["meta"])
        if meta.get("ma_parent_session_id"):
            parent_ids.append(meta["ma_parent_session_id"])

    candidate_ids, validate_runs = await _candidate_ids(conn, schema, connection_id, session_ids)
    dataset_ids = await _dataset_ids(conn, schema, candidate_ids, session_ids)
    skill_run_ids = await _skill_replay_runs(conn, schema, candidate_ids, dataset_ids, validate_runs)
    dataset_run_rows = await conn.fetch(
        f"SELECT run_id FROM {schema}.dataset_replay_runs "
        "WHERE dataset_id = ANY($1::text[]) OR run_id = ANY($1::text[])",
        dataset_ids,
    ) if dataset_ids else []
    dataset_run_ids = [row["run_id"] for row in dataset_run_rows]
    preps = list(dict.fromkeys(skill_run_ids + dataset_run_ids))

    await _delete_values(conn, schema, "skill_replay_cases", "run_id", skill_run_ids)
    await _delete_values(conn, schema, "dataset_replay_cases", "run_id", dataset_run_ids)
    await _delete_values(conn, schema, "replay_preparations", "run_id", preps)
    await _delete_values(conn, schema, "skill_replay_runs", "run_id", skill_run_ids)
    await _delete_values(conn, schema, "dataset_replay_runs", "run_id", dataset_run_ids)

    for table in ("dataset_case_archives", "dataset_cases", "dataset_revisions", "datasets"):
        await _delete_values(conn, schema, table, "dataset_id", dataset_ids)
    for table in ("skill_candidate_files", "skill_candidate_events", "skill_candidates"):
        await _delete_values(conn, schema, table, "candidate_id", candidate_ids)

    await _delete_values(conn, schema, "skill_evidence", "session_id", session_ids)
    await _delete_values(conn, schema, "skill_evolution_sessions", "session_id", session_ids)
    await _delete_values(conn, schema, "skill_range_receipts", "session_id", session_ids)
    await _delete_values(conn, schema, "skill_experience_sessions", "session_id", session_ids)
    await _delete_overlap(conn, schema, "skill_experience_topic_changes",
                          "source_session_ids", session_ids)
    if candidate_ids:
        await _delete_values(conn, schema, "skill_experience_topic_changes",
                             "candidate_id", candidate_ids)
    for table in ("context_events", "context_refs", "context_sessions", "context_snapshots",
                  "context_usage"):
        await _delete_values(conn, schema, table, "session_id", session_ids)

    rows = await conn.fetch(
        f"SELECT command_id FROM {schema}.skill_evolution_branches "
        "WHERE session_ids && $1::text[]", session_ids) if session_ids else []
    branch_commands = sorted({row["command_id"] for row in rows})
    if session_ids:
        await conn.execute(
            f"DELETE FROM {schema}.skill_evolution_branches WHERE session_ids && $1::text[]",
            session_ids)
    if branch_commands:
        empty = await conn.fetch(
            f"SELECT c.command_id FROM {schema}.skill_commands c WHERE c.command_id = ANY($1::text[]) "
            f"AND NOT EXISTS (SELECT 1 FROM {schema}.skill_evolution_branches b "
            "WHERE b.tenant_id = c.tenant_id AND b.command_id = c.command_id)",
            branch_commands,
        )
        await _delete_values(conn, schema, "skill_commands", "command_id",
                             [row["command_id"] for row in empty])
    experience_commands = await _experience_command_ids(conn, schema, connection_id, session_ids)
    await _delete_values(conn, schema, "skill_commands", "command_id", experience_commands)

    await _delete_values(conn, schema, "workbench_usage_events", "connection_id", [connection_id])
    await _delete_values(conn, schema, "workbench_usage_events", "source_session_id",
                         list(set(parent_ids) | set(session_ids)))
    await _delete_values(conn, schema, "workbench_usage_projection", "archive_id", session_ids)
    await _delete_values(conn, schema, "workbench_usage_projection", "content_hash", content_hashes)
    await conn.execute(
        f"DELETE FROM {schema}.workbench_usage_projection WHERE starts_with(source_key, $1)",
        connection_id + ":",
    )

    await _delete_storage_objects(conn, schema, tenant_id, ingestion_ids)
    task_ids = []
    if ingestion_ids:
        rows = await conn.fetch(
            f"SELECT task_id FROM {schema}.worker_tasks "
            "WHERE subject_type = 'ingestion' AND subject_id = ANY($1::text[])", ingestion_ids)
        task_ids = [row["task_id"] for row in rows]
        await _delete_values(conn, schema, "worker_tasks", "subject_id", ingestion_ids)
        await _delete_values(conn, schema, "session_stage_results", "ingestion_id", ingestion_ids)
        await _delete_values(conn, schema, "ingestions", "ingestion_id", ingestion_ids)
    if task_ids:
        await _delete_values(conn, schema, "task_logs", "task_id", task_ids)
    await _delete_values(conn, schema, "sessions", "session_id", session_ids)

    await delete_connection_records(conn, schema, connection_id, keep_task_id=keep_task_id)
    return {
        "sessions": len(session_ids),
        "candidates": len(candidate_ids),
        "datasets": len(dataset_ids),
        "replay_runs": len(skill_run_ids) + len(dataset_run_ids),
    }
