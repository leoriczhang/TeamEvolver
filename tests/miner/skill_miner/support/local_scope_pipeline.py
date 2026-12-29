"""Fresh local routing remains lossless and reusable through the full two-round host pipeline."""

from __future__ import annotations

from team_miner.skill_miner.source_scope import SOURCE_SCOPE_PROTOCOL_V3
from tests.miner.skill_miner.support.direct_workflow_planning import DirectOwner


class LocalScopeOwner(DirectOwner):
    def new(self, count=8):
        job, entries = super().new(count)
        return self.repo.update_job(job["job_id"], staged_source_scope_protocol=SOURCE_SCOPE_PROTOCOL_V3), entries
