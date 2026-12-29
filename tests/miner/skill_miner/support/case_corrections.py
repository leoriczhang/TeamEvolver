"""Generated role-name omissions are source-bound projections, never rewrites of Native evidence."""

from __future__ import annotations

from team_miner.skill_miner import bounded_compile_plan as planning
from team_miner.skill_miner.ov_staged_orchestration import _save
from tests.miner.skill_miner.fixtures import build_document


def fixture(root):
    chunk = planning.source_chunks("客户别名zhanglei，未命名的规划师询问客户已准备的费用。", "viking://original/dialogue.md")[0]
    chunk["ordinal"] = 0
    _save(root / "chunks/00000000.json", chunk)
    _save(root / "chunk-ids" / (chunk["id"] + ".json"), {"ordinal": 0})
    value = build_document("collect-finance", [{"query": "你是规划师张磊，请收集客户张先生的财务信息。"}])["cases"][0]
    value["case_id"] = "collect-finance-case-01"
    value["provenance"]["session_ids"] = [chunk["source_uri"]]
    _save(root / "cases/collect-finance/00.json", value)
    context = {"case_id": value["case_id"], "input_ids": [chunk["id"]], "source_refs": [chunk["source_uri"]]}
    _save(root / "case-batches/collect-finance/outcomes/accepted-00.json",
          {"status": "valid", "context": context, "case": value})
    return value, chunk
