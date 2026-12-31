"""Wire contract for Agent-initiated Session ingestion."""

from __future__ import annotations

from typing import Any

from teamevolver.client.file_access import MAX_EVENTS
from teamevolver.skill_files import paired_calls, valid_receipt

SESSION_SCHEMA = "teamevolver.agent-session.v2"
CAPTURE_SOURCES = {"skill-report", "native-trajectory", "trae-hooks", "trae-rollout", "qwenwork-hooks",
                   "qwenwork-journal", "antigravity-hooks", "zcode-journal", "cursor-hooks"}
CAPTURE_GAPS = {"delegated-trace-unavailable", "tool-result-unattributed", "tool-content-truncated",
                "desktop-completion-unconfirmed"}
CLIENT_TURN_FIELDS = {"turn_num", "client_turn_id", "timestamp", "prompt_text", "response_text", "tool_calls",
                      "tool_results", "used_skills", "injected_skills", "skill_refs", "context_usage", "models",
                      "capture", "evolution_eligible", "skill_file_events"}
THREAD_FIELDS = (CLIENT_TURN_FIELDS - {"client_turn_id", "context_usage", "evolution_eligible"}) | {
    "session_thread_id", "agent_id", "agent_name", "parent_tool_call_id", "parent_session_thread_id", "trace_id",
}
THREAD_IDENTITIES = ("session_thread_id", "agent_id", "parent_tool_call_id", "trace_id")


class AgentProtocolError(ValueError):
    """Raised when a versioned Agent payload violates its wire contract."""


def is_current_session_payload(payload: dict[str, Any]) -> bool:
    return (
        payload.get("schema_version") == SESSION_SCHEMA
        or str(payload.get("protocol_version") or "").startswith("2.")
    )


def normalize_session_envelope(payload: dict[str, Any]) -> dict[str, Any]:
    from teamevolver.security.agent_principal import normalize_user_id

    if not isinstance(payload, dict):
        raise AgentProtocolError("session payload must be an object")
    if payload.get("schema_version") != SESSION_SCHEMA:
        raise AgentProtocolError("unsupported session schema")
    if payload.get("protocol_version") != "2.0":
        raise AgentProtocolError("PROTOCOL_VERSION_UNSUPPORTED")
    runtime = payload.get("runtime") or {}
    context = payload.get("runtime_context") or {}
    if not isinstance(runtime, dict) or not isinstance(context, dict):
        raise AgentProtocolError("runtime and runtime_context must be objects")
    if "integration_id" in runtime or "external_subject" in context:
        raise AgentProtocolError("retired Agent identity fields are not accepted")
    runtime_type = str(runtime.get("type") or "").strip().lower()
    if not runtime_type:
        raise AgentProtocolError("V2 session runtime.type is required")
    if not str(payload.get("session_id") or "").strip():
        raise AgentProtocolError("V2 session session_id is required")
    try:
        user_id = normalize_user_id(context.get("user_id"))
    except ValueError as exc:
        raise AgentProtocolError(str(exc)) from exc
    turns = payload.get("turns")
    if not isinstance(turns, list) or not turns or any(not isinstance(turn, dict) for turn in turns):
        raise AgentProtocolError("V2 session turns must be a non-empty list of objects")
    for turn in turns:
        _capture(turn.get("capture"), runtime_type)
        _file_events(turn)
        if "evolution_eligible" in turn and type(turn["evolution_eligible"]) is not bool:
            raise AgentProtocolError("turn.evolution_eligible must be boolean")
        if "models" in turn and (not isinstance(turn["models"], list) or
                                 any(not isinstance(m, str) or not m.strip() for m in turn["models"])):
            raise AgentProtocolError("turn.models must be a list of model names")
        usage = turn.get("context_usage")
        if usage is not None and not isinstance(usage, dict):
            raise AgentProtocolError("context_usage must be an object")
        for key in ("memory_refs", "skill_refs"):
            if isinstance(usage, dict) and key in usage and not isinstance(usage[key], list):
                raise AgentProtocolError(f"context_usage.{key} must be a list")
    return {
        **payload, "schema_version": SESSION_SCHEMA, "protocol_version": "2.0",
        "turns": [{**turn, "agent_threads": _delegated_threads(turn, runtime)}
                  if "agent_threads" in turn and runtime_type != "managed-agents" else turn for turn in turns],
        "runtime": {key: value for key, value in {**runtime, "type": runtime_type}.items() if key != "integration_id"},
        "runtime_context": {
            key: value for key, value in {**context, "user_id": user_id}.items() if key != "external_subject"
        },
    }


def _file_events(record):
    if "skill_file_events" not in record:
        return
    items = record["skill_file_events"]
    if not isinstance(items, list) or len(items) > MAX_EVENTS:
        raise AgentProtocolError("Invalid Skill file event list")
    if not items:
        return
    if not isinstance(record.get("tool_calls"), list) or not isinstance(record.get("tool_results"), list):
        raise AgentProtocolError("File access requires paired tool results")
    calls = paired_calls(record)
    for receipt in items:
        if not valid_receipt(receipt) or receipt["event_id"] not in calls:
            raise AgentProtocolError("Invalid or unpaired Skill file event")


def _capture(value, runtime_type):
    if value is None:
        return
    required = {"source", "status", "unpaired_tool_calls"}
    if (not isinstance(value, dict) or not required <= set(value) <= required | {"gaps"}
            or not isinstance(source := value["source"], str) or source not in CAPTURE_SOURCES
            or value["status"] not in ("partial", "native")
            or type(value["unpaired_tool_calls"]) is not int or value["unpaired_tool_calls"] < 0
            or (source not in {"skill-report", "native-trajectory"} and not source.startswith(runtime_type + "-"))):
        raise AgentProtocolError("Invalid turn capture provenance")
    gaps = value.get("gaps", [])
    if (not isinstance(gaps, list) or any(not isinstance(g, str) or g not in CAPTURE_GAPS for g in gaps)
            or len(set(gaps)) != len(gaps)
            or (value["status"] == "native" and (source == "skill-report" or value["unpaired_tool_calls"] or gaps))):
        raise AgentProtocolError("Invalid turn capture provenance")


def client_session_envelope(body: dict[str, Any]) -> dict[str, Any]:
    """Client uploads cannot select privileged sources, MA identities or analysis overrides."""
    runtime = body["runtime"]
    if runtime["type"] == "managed-agents":
        raise AgentProtocolError("CLIENT_RUNTIME_NOT_ALLOWED")
    fields = ("schema_version", "protocol_version", "session_id", "business_time", "turns", "metrics")
    context = body["runtime_context"]
    return {
        **{key: body[key] for key in fields if key in body},
        "turns": [_client_turn(turn, runtime) for turn in body["turns"]],
        "runtime": {key: runtime[key] for key in ("type", "version", "agent_graph") if key in runtime},
        "runtime_context": {key: context[key] for key in ("user_id", "client_source_id") if key in context},
    }


def _client_turn(turn, runtime):
    result = {k: v for k, v in turn.items() if k in CLIENT_TURN_FIELDS}
    if "agent_threads" in turn:
        result["agent_threads"] = _delegated_threads(turn, runtime)
    return result


def _delegated_threads(turn, runtime):
    raw = turn["agent_threads"]
    if not isinstance(raw, list) or len(raw) > 128:
        raise AgentProtocolError("Invalid delegated thread list")
    graph = runtime.get("agent_graph")
    agents = graph.get("agents") if isinstance(graph, dict) else None
    parent = turn.get("tool_calls") or []
    if not isinstance(parent, list):
        raise AgentProtocolError("Invalid delegated parent tool list")
    calls = {call.get("id") for call in parent if isinstance(call, dict) and isinstance(call.get("id"), str)}
    threads, seen = [], {}
    for item in raw:
        parent_id = item.get("parent_session_thread_id", "") if isinstance(item, dict) else None
        allowed_calls = (seen.get(parent_id) if isinstance(parent_id, str) and parent_id else calls)
        if (not isinstance(item, dict) or any(not isinstance(item.get(k), str) or not item[k].strip()
                                             or len(item[k]) > 256 for k in THREAD_IDENTITIES)
                or not isinstance(parent_id, str) or allowed_calls is None or item["session_thread_id"] in seen
                or item["parent_tool_call_id"] not in allowed_calls
                or not isinstance(agents, dict) or item["agent_id"] not in agents
                or item["agent_id"] == graph.get("entry_agent_id")):
            raise AgentProtocolError("Delegated thread does not identify a parent call and child agent")
        if not isinstance(item.get("prompt_text"), str) or not isinstance(item.get("response_text"), str):
            raise AgentProtocolError("Delegated thread prompt and response must be text")
        for field in ("tool_calls", "tool_results", "skill_refs", "used_skills", "injected_skills", "models"):
            if field in item and not isinstance(item[field], list):
                raise AgentProtocolError("Invalid delegated thread evidence list")
        _file_events(item)
        _capture(item.get("capture"), str(runtime.get("type", "")).strip().lower())
        seen[item["session_thread_id"]] = {call["id"] for call in item.get("tool_calls", [])
                                           if isinstance(call, dict) and isinstance(call.get("id"), str)}
        threads.append({k: v for k, v in item.items() if k in THREAD_FIELDS})
    return threads
