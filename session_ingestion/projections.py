"""Compact Session metadata used by bounded console list queries."""
from __future__ import annotations

import copy
from collections.abc import Mapping

from .evolution_consent import allows_evolution
from .skill_versions import _version, session_skill_versions
from .submission import request_title

CLIENT_SKILL_PROJECTION_REVISION = 3


def _clean_title(value) -> str:
    return request_title(value)


def turn_models(turn: Mapping) -> list[str]:
    """Only use names attributed to this turn by the originating runtime."""
    names = []
    for record in [turn, *(turn.get("agent_threads") or [])]:
        if not isinstance(record, Mapping):
            continue
        trace = record.get("_langfuse")
        for values in (record.get("models"), trace.get("models") if isinstance(trace, Mapping) else None):
            if isinstance(values, list):
                names.extend(values)
        names.append(record.get("model"))
        names.extend(m.get("model") for m in record.get("messages") or []
                     if isinstance(m, Mapping) and m.get("role") == "assistant")
    return list(dict.fromkeys(n.strip() for n in names if isinstance(n, str) and n.strip()))


def session_models(session: Mapping) -> list[str]:
    names = [n for t in session.get("turns") or [] if isinstance(t, Mapping) for n in turn_models(t)]
    model = session.get("model")
    if isinstance(model, str) and model.strip():
        names.append(model.strip())
    return list(dict.fromkeys(names))


def _session_title(session: Mapping, meta: Mapping) -> str:
    for value in (meta.get("title"), session.get("title")):
        title = _clean_title(value)
        if title:
            return title
    for turn in session.get("turns") or []:
        if isinstance(turn, Mapping):
            title = _clean_title(turn.get("prompt_text"))
            if title:
                return title
    for message in session.get("messages") or []:
        if isinstance(message, Mapping) and message.get("role") == "user":
            title = _clean_title(message.get("content"))
            if title:
                return title
    return ""


def session_list_meta(session: Mapping, meta: Mapping | None = None, *, skill_names=None) -> dict:
    result = copy.deepcopy(dict(meta or session.get("meta") or {}))
    metadata = session.get("metadata")
    if isinstance(metadata, Mapping) and isinstance(metadata.get("split_from_session"), str):
        result["split_from_session"] = metadata["split_from_session"]
    turns = [turn for turn in session.get("turns") or [] if isinstance(turn, Mapping)]
    evidence_turns = [
        item for turn in turns for item in [turn, *(turn.get("agent_threads") or [])]
        if isinstance(item, Mapping)
    ]
    used_skills: list[str] = []
    for raw in [
        *(session.get("used_skills") or []),
        *(name for turn in evidence_turns for key in ("used_skills", "read_skills", "modified_skills")
          for name in turn.get(key) or []),
    ]:
        name = str(raw.get("skill_name") or raw.get("name") or "") if isinstance(raw, Mapping) else str(raw or "")
        name = name.strip()
        if name and name not in used_skills:
            used_skills.append(name)
    runtime_context = session.get("runtime_context") if isinstance(session.get("runtime_context"), Mapping) else {}
    runtime = session.get("runtime") if isinstance(session.get("runtime"), Mapping) else {}
    source = runtime_context.get("client_source_id")
    client_source = isinstance(source, str) and len(source) == 64 and all(c in "0123456789abcdef" for c in source)
    local_catalog = client_source and runtime.get("type") != "hermes-agent"
    available_skills: list[str] = []
    for turn in evidence_turns:
        # Portable clients predating versioned catalog refs only sent these names.
        # They are visibility metadata, not Skill-use signals or inferred versions.
        if local_catalog:
            for value in turn.get("injected_skills") or []:
                if isinstance(value, str) and value.strip() and value.strip() not in available_skills:
                    available_skills.append(value.strip())
        for ref in turn.get("skill_refs") or []:
            if not isinstance(ref, Mapping) or ref.get("source") != "configured":
                continue
            name = str(ref.get("name") or ref.get("skill_name") or "").strip()
            if name and name not in available_skills:
                available_skills.append(name)
    if isinstance(runtime.get("type"), str):
        result["runtime_type"] = runtime["type"]
    if client_source:
        result["client_source_id"] = source
        if local_catalog:
            result["client_skill_projection_revision"] = CLIENT_SKILL_PROJECTION_REVISION
            if not allows_evolution(session):
                result["evolution_eligible"] = False
        keys = [t.get("client_turn_id") for t in turns]
        if keys and all(isinstance(k, str) and len(k) == 64 and all(c in "0123456789abcdef" for c in k) for k in keys):
            result["client_turn_ids"] = keys
    if runtime.get("type") == "managed-agents":
        result.update({
            "ma_connection_id": runtime.get("connection_id"),
            "ma_parent_session_id": runtime_context.get("source_session_id"),
        })
    trace_id = next((
        str(value).strip() for value in (
            result.get("trace_id"),
            session.get("trace_id"),
            runtime_context.get("trace_id"),
            result.get("session_id"),
            runtime_context.get("source_session_id"),
            session.get("session_id"),
        ) if str(value or "").strip()
    ), "")
    result.update(num_turns=len(turns), used_skills=used_skills)
    captures = [turn["capture"] for turn in evidence_turns if isinstance(turn.get("capture"), Mapping)]
    if captures:
        result["capture"] = {"sources": sorted({c["source"] for c in captures if isinstance(c.get("source"), str)}),
                             "partial_turns": sum(c.get("status") == "partial" for c in captures),
                             "unpaired_tool_calls": sum(c.get("unpaired_tool_calls", 0) for c in captures
                                                        if type(c.get("unpaired_tool_calls")) is int)}
    result["models"] = session_models(session)
    if available_skills:
        result["available_skills"] = available_skills
    title = _session_title(session, result)
    result["title_projection_empty"] = not bool(title)
    if title:
        result["title"] = title
    if trace_id:
        result["trace_id"] = trace_id
    versions = session_skill_versions(session, skill_names, meta=result)
    graph = runtime.get("agent_graph") or {}
    # Modern clients report catalog membership by turn. Their graph also
    # includes verified uses outside that catalog (e.g. a previous Skill root).
    has_turn_catalog = local_catalog and any(
        isinstance(ref, Mapping) and "used" in ref for turn in evidence_turns for ref in turn.get("skill_refs") or [])
    configured_keys = {
        (str(ident), ref.get("skill_id"), _version(ref.get("version")))
        for ident, agent in (graph.get("agents") or {}).items() if isinstance(agent, Mapping)
        for ref in agent.get("skills") or [] if isinstance(ref, Mapping) and ref.get("skill_id")
    } if not has_turn_catalog else {
        (str(turn.get("agent_id") or graph.get("entry_agent_id")), ref.get("skill_id"), _version(ref.get("version")))
        for turn in evidence_turns for ref in turn.get("skill_refs") or []
        if isinstance(ref, Mapping) and ref.get("source") == "configured" and ref.get("skill_id")
    }
    configured = [row for row in versions if (row["agent_id"], row["skill_id"], row["version"]) in configured_keys]
    fields = ("name", "skill_id", "version", "agent_id", "agent_name", "unknown_reason")
    result["used_skill_versions"] = [
        {key: row[key] for key in fields} for row in versions if row["usage"] == "used"
    ]
    result["available_skill_versions"] = [
        {key: row[key] for key in fields} for row in configured
    ]
    # An archive produced without the name reader is enriched once by the list
    # query. Cache only the compact projection, never the full runtime graph.
    result["skill_versions_revision"] = int(
        skill_names is not None or all(row["name"] != row["skill_id"] for row in versions)
    )
    result["used_skills"] = list(dict.fromkeys([
        *used_skills, *(row["name"] for row in versions if row["usage"] == "used"),
    ]))
    if available_skills or result["available_skill_versions"]:
        result["available_skills"] = list(dict.fromkeys([
            *available_skills, *(row["name"] for row in configured),
        ]))
    return result
