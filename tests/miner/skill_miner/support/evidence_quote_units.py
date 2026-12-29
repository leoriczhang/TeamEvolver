"""Inert tests for source-ID citations, complete coverage and one audited protocol upgrade."""

from __future__ import annotations

from team_miner.skill_miner import evidence_quote_units as units
from tests.miner.skill_miner.support.deferred_evidence_review import response


def id_response(packet, outcome="candidate", *, selected=None, reason="Original rules support this procedure."):
    value = response(packet, outcome, reason=reason)
    value["schema_version"] = units.QUOTE_SCHEMA
    row = value["reviews"][0]
    row.pop("supporting_quotes")
    row["supporting_quote_ids"] = [packet["evidence"][0]["id"]] if selected is None else selected
    if not row["supporting_quote_ids"]:
        row["partial_steps"] = []
    else:
        row["partial_steps"] = [{"text": "Retain the original decision condition.", "quote_indexes": [0]}]
    return value
