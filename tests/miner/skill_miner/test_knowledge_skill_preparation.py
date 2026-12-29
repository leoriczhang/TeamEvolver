"""Mechanical source preservation in the compiler Skill's own preparation script."""
import json

import pytest

from tests.miner.skill_miner.support.knowledge_skill_preparation import PREP, Workspace, identity, put


def test_original_tables_own_ids_and_multi_point_scenes_override_prompt_examples(tmp_path):
    workspace = Workspace(tmp_path)
    rid, folder = workspace.point()
    result = PREP.run(tmp_path, {"mode": "prepare", "input_record_id": rid})
    config = json.loads((folder / result["config_content_ref"]).read_text())
    assert [row["id"] for row in config["tasks"]] == ["11"]
    assert [row["id"] for row in config["scenes"]] == ["21"]
    assert config["scenes"][0]["knowledge_point_ids"] == ["1", "2"]
    assert config["tasks"][0]["description"] == '原答案含"引号"'
    assert "999" in config["instructor_policy"]["text"]
    assert len(config["source_manifest"]) == 6
    (folder / result["skill_content_ref"]).write_text("已经写好的教学流程", encoding="utf-8")
    PREP.run(tmp_path, {"mode": "prepare", "input_record_id": rid})
    assert (folder / result["skill_content_ref"]).read_text() == "已经写好的教学流程"


def test_incomplete_original_permissions_fail_without_creating_fake_configuration(tmp_path):
    workspace = Workspace(tmp_path)
    rid, folder = workspace.point()
    record_path = workspace.base / "records" / (rid + ".json")
    record = json.loads(record_path.read_text())
    record["source_refs"] = [r for r in record["source_refs"] if r not in workspace.ids_by_file["对练场景.md"]]
    put(record_path, record)
    with pytest.raises(ValueError, match="six complete originals"):
        PREP.run(tmp_path, {"mode": "prepare", "input_record_id": rid})
    assert not (folder / "compiled_skill").exists()


def test_revision_index_has_no_business_body_and_preparation_copies_old_skill_bytes(tmp_path):
    workspace = Workspace(tmp_path)
    old_text = "旧正文第一行\r\n第二行保持原样\r\n"
    ids = workspace.add_source("viking://resources/test/source/revision/compiled_skill/knowledge-1/SKILL.md", old_text)
    folder = workspace.drafts / "old-skill-index"
    put(folder / "assignment.json", {"inputs": [{"id": rid} for rid in ids]})
    indexed = PREP.run(tmp_path, {"mode": "index", "source_range_ids": ids})
    response = json.loads((folder / indexed["record_response_ref"]).read_text())
    fields = response["records"][0]["payload"]
    assert fields["kind"] == "context-locator" and fields["is_factual"] is False
    assert old_text not in json.dumps(fields, ensure_ascii=False)
    index_id = identity("old-skill-index")
    put(workspace.base / "records" / (index_id + ".json"),
        {"parents": ids, "source_refs": ids, "payload_ref": "payloads/" + index_id})
    put(workspace.base / "payloads" / (index_id + ".json"), {"fields": fields})
    rid, caller = workspace.point(operation="revise", extra_indexes=[index_id], extra_sources=ids)
    prepared = PREP.run(tmp_path, {"mode": "prepare", "input_record_id": rid})
    assert (caller / prepared["skill_content_ref"]).read_bytes() == old_text.encode()
    assert prepared["script_prepared_publish_files"] == [prepared["analysis_content_ref"]]
    assert not (caller / "compiled_skill/knowledge-1/references/knowledge-config.json").exists()


def test_source_gap_is_reported_instead_of_silently_dropping_text(tmp_path):
    workspace = Workspace(tmp_path)
    ids = workspace.ids_by_file["对练任务.md"]
    with pytest.raises(ValueError, match="gap"):
        PREP.join_ranges([(rid, PREP.sources(tmp_path, [rid])[rid]) for rid in ids[1:]])
