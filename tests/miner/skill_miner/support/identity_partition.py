"""Fresh partition review uses bounded public Compile calls, without a source-overlap graph."""

from __future__ import annotations

from team_miner.skill_miner.candidate_identity import (
    IDENTITY_GROUP_SCHEMA_V2,
    IDENTITY_PARTITION_PROTOCOL,
)
from team_miner.skill_miner.source_scope import SOURCE_SCOPE_PROTOCOL_V3


def state():
    return {
        "execution_protocol": "te-mining-optimized.v1",
        "identity_partition_protocol": IDENTITY_PARTITION_PROTOCOL,
        "source_scope_protocol": SOURCE_SCOPE_PROTOCOL_V3,
        "language_policy": {"version": 1, "basis": "frozen_original_source", "language": "zh-CN"},
        "identity_partition_packet_budget": 32000,
        "identity_pass": 0, "identity_cursor": 0,
    }


def output(context, *, merge=False):
    ids = context["identity_ids"]
    return {
        "schema_version": IDENTITY_GROUP_SCHEMA_V2, "candidate_ids": list(ids),
        "groups": ([{"candidate_ids": list(ids), "survivor_candidate_id": ids[-1], "reason": "完整相同流程"}]
                   if merge else [{"candidate_ids": [identity], "survivor_candidate_id": identity,
                                   "reason": "不同独立终态"} for identity in ids]),
    }
