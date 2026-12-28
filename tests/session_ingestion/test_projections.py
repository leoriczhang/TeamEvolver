from session_ingestion.projections import session_list_meta, turn_models


def test_models_are_attributed_to_source_turns_not_session_defaults_or_judges():
    turns = [{"_langfuse": {"models": ["A", "A", "B"]}}, {"models": ["B"]}, {"judge": {"model": "judge"}}]
    assert [turn_models(t) for t in turns] == [["A", "B"], ["B"], []]
    assert session_list_meta({"turns": turns, "model": "B"})["models"] == ["A", "B"]


def test_session_list_meta_prefers_explicit_title_and_normalizes_whitespace():
    value = session_list_meta(
        {"title": "  Build   a weekly\nreport ", "turns": [{"prompt_text": "Ignored prompt"}]},
    )
    assert value["title"] == "Build a weekly report"


def test_session_list_meta_uses_first_user_prompt_when_title_is_missing():
    value = session_list_meta({
        "turns": [
            {"prompt_text": "解释缓存命中后为什么不访问数据库", "response_text": "因为结果已在缓存中"},
            {"prompt_text": "补充箭头", "response_text": "完成"},
        ],
    })
    assert value["title"] == "解释缓存命中后为什么不访问数据库"


def test_available_catalog_is_distinct_from_child_actual_usage():
    value = session_list_meta({"turns": [
        {"skill_refs": [{"name": "audio", "source": "configured", "used": False},
                        {"name": "delivery", "source": "configured", "used": False}],
         "agent_threads": [{"used_skills": ["audio"], "read_skills": [{"skill_name": "audio"}]}]},
    ]})
    assert value["used_skills"] == ["audio"]
    assert value["available_skills"] == ["audio", "delivery"]


def test_list_versions_preserve_snapshot_and_do_not_turn_configured_skills_into_usage():
    session = {"runtime": {"agent_graph": {"entry_agent_id": "root", "agents": {
        "root": {"name": "director", "skills": [{"skill_id": "audio", "version": "3"}]},
    }}}, "turns": [{"skill_refs": [{"name": "audio-name", "source": "configured", "used": False}]}]}
    archive = session_list_meta(session)
    assert archive["skill_versions_revision"] == 0
    shown = session_list_meta(session, skill_names={"audio": "audio-name"})
    assert shown["skill_versions_revision"] == 1
    assert shown["used_skills"] == shown["used_skill_versions"] == []
    assert shown["available_skills"] == ["audio-name"]
    assert shown["available_skill_versions"][0]["version"] == "3"
    assert shown["available_skill_versions"][0]["agent_name"] == "director"


def test_call_without_a_snapshot_is_used_but_cannot_be_presented_as_configured():
    shown = session_list_meta({"turns": [{"skill_refs": [{
        "name": "audio-name", "skill_id": "missing-reference", "source": "skill-tool", "used": True,
    }]}]})
    assert shown["used_skills"] == ["audio-name"]
    assert shown["used_skill_versions"][0]["version"] is None
    assert shown["available_skill_versions"] == []


def test_existing_portable_archive_projects_versionless_catalog_without_faking_use():
    shown = session_list_meta({"runtime": {"type": "codex"}, "runtime_context": {"client_source_id": "a" * 64},
                              "turns": [{"injected_skills": ["one", "two"], "used_skills": ["local"]}]})
    assert shown["available_skills"] == ["one", "two"]
    assert shown["used_skills"] == ["local"] and shown["available_skill_versions"] == []


def test_grouped_unanalyzed_session_combines_available_catalog_and_partial_flags():
    from session_ingestion.conversation_page import combine

    common = {"timestamp": "2026-12-28", "ingested_at": "2026-12-28", "num_turns": 1, "source": "push",
              "title": "Original conversation", "used_skills": [], "used_skill_versions": []}
    a = {**common, "session_id": "one", "available_skills": ["workflow"], "meta": {}}
    b = {**common, "session_id": "two", "available_skills": ["checks"], "meta": {"capture": {
        "sources": ["skill-report"], "partial_turns": 1, "unpaired_tool_calls": 0,
    }}}
    combined, = combine([{"gid": "one"}, {"gid": "one"}], [a, b])
    assert combined["available_skills"] == ["workflow", "checks"]
    assert combined["meta"]["capture"] == b["meta"]["capture"]


def test_paired_versioned_references_outside_catalog_are_not_available():
    used = {"name": "workflow", "skill_id": "workflow-id", "version": 1}
    listed = {"name": "notes", "skill_id": "notes-id", "version": 2}
    value = session_list_meta({"runtime_context": {"client_source_id": "c" * 64}, "runtime": {
        "type": "antigravity", "agent_graph": {"entry_agent_id": "main",
        "agents": {"main": {"name": "antigravity", "skills": [used, listed]}}}}, "turns": [{"skill_refs": [
            {**used, "source": "tool-path", "used": True, "event_id": "read"},
            {**listed, "source": "configured", "used": False},
        ]}]})
    assert [(r["name"], r["version"]) for r in value["used_skill_versions"]] == [("workflow", "1")]
    assert [(r["name"], r["version"]) for r in value["available_skill_versions"]] == [("notes", "2")]
