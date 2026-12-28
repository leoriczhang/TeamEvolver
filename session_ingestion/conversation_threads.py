"""Reconcile monotonic delegated-thread additions without rewriting batch receipts."""

from .schemas import session_payload_hash


def parent_projection(turn):
    excluded = {"turn_num", "client_turn_id", "archive_sources", "agent_threads", "evolution_eligible"}
    result = {key: value for key, value in turn.items() if key not in excluded}
    capture = result.get("capture")
    if isinstance(capture, dict) and "delegated-trace-unavailable" in (capture.get("gaps") or []):
        remaining = [g for g in capture["gaps"] if g != "delegated-trace-unavailable"]
        if capture.get("source") == "native-trajectory" and not remaining and not capture.get("unpaired_tool_calls"):
            result.pop("capture")
        else:
            result["capture"] = {k: v for k, v in capture.items() if k != "gaps"}
            if remaining:
                result["capture"]["gaps"] = remaining
            elif not result["capture"].get("unpaired_tool_calls") and capture.get("source") != "skill-report":
                result["capture"]["status"] = "native"
    return result


def child_signature(thread):
    return session_payload_hash({k: v for k, v in thread.items() if k != "turn_num"})


def merge_children(target, incoming):
    """Only merge if any overlapping child identities carry exactly the same evidence."""
    previous, update = target.get("agent_threads") or [], incoming.get("agent_threads") or []
    if any(not isinstance(t, dict) or not isinstance(t.get("session_thread_id"), str) for t in [*previous, *update]):
        return False
    old = {t["session_thread_id"]: child_signature(t) for t in previous}
    if any(t["session_thread_id"] in old and old[t["session_thread_id"]] != child_signature(t) for t in update):
        return False
    if previous or update:
        both = [*previous, *(t for t in update if t["session_thread_id"] not in old)]
        target["agent_threads"] = [{**t, "turn_num": i} for i, t in enumerate(both, 1)]
    before, after = target.get("capture"), incoming.get("capture")
    if (isinstance(before, dict) and "delegated-trace-unavailable" in (before.get("gaps") or []) and update
            and "delegated-trace-unavailable" not in ((after or {}).get("gaps") or [])):
        if after is None:
            target.pop("capture")
        else:
            target["capture"] = dict(after)
    return True
