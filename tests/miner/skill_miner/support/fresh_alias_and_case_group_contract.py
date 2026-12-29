"""Fresh machine aliases and Case groups retain the host's exact frozen authorities."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import httpx

from team_miner.skill_miner.ov_staged_orchestration import (
    _read,
)
from team_miner.skill_miner.planning_aliases import PROTOCOL
from tests.miner.skill_miner.support.direct_workflow_planning import DirectFake
from tests.miner.skill_miner.support.extract_batches import begin
from tests.miner.skill_miner.support.local_scope_pipeline import LocalScopeOwner


class AliasFake(DirectFake):
    def __init__(self):
        super().__init__()
        self.bad_aliases = []
        self.lose_plan_ack = False

    async def request(self, account, method, path, **kwargs):
        result = await super().request(account, method, path, **kwargs)
        request = kwargs.get("json", {})
        if method != "POST" or path != "/api/v1/compile" or "/stages/plan-" not in request["from"][0]:
            return result
        target = request["to"] + "/selection.json"
        value = json.loads(self.contents[target])
        if self.bad_aliases:
            mutation = self.bad_aliases.pop(0)
            origins = value["skills"][0]["derived_from"]
            if mutation == "unknown":
                origins[0] = "m999"
            elif mutation == "duplicate":
                origins.append(origins[0])
            elif mutation == "missing":
                origins.pop()
            elif mutation == "role":
                origins[0] = value["input_ids"][0]
            self.contents[target] = json.dumps(value, ensure_ascii=False)
        if self.lose_plan_ack:
            self.lose_plan_ack = False
            raise httpx.ReadTimeout("Plan accepted but its acknowledgement was lost")
        return result


class AliasOwner(LocalScopeOwner):
    def __init__(self, root):
        super().__init__(root)
        self.ov = self.fixture.ov = AliasFake()

    def new(self, count=8):
        job, entries = super().new(count)
        # The original fixture's long documents are unnecessary for metadata recovery.
        # Distinct complete local originals still travel through real extraction/scoping.
        for index, entry in enumerate(entries):
            text = (f"Refund procedure {index}: collect the request, verify the supplied policy "
                    "and explain the result.\n")
            path = Path(entry["local_path"])
            path.write_text(text, encoding="utf-8")
            entry.update(sha256=hashlib.sha256(text.encode()).hexdigest(), content_bytes=len(text.encode()),
                         relative_path=f"original/原始政策-{index}-" + "源" * 80 + ".md")
        return self.repo.update_job(job["job_id"], staged_planning_alias_protocol=PROTOCOL,
                                    staged_case_group_protocol=""), entries


async def first_selection(owner, count=8):
    job = await begin(owner, count)
    for _ in range(100):
        root, state = await owner._staged_load(job)
        if (state.get("current") or {}).get("stage") == "plan":
            return job, root, state
        assert job["status"] not in {"failed", "stopped"}, job.get("error")
        job = await owner._advance_staged_round(job, owner.ov.tasks[job["ov_task_id"]])
    raise AssertionError("No bounded selection assignment was submitted")


def frozen_child(root, current):
    folder = root / "children" / current["child"]
    return {str(path.relative_to(root)): path.read_bytes() for path in folder.iterdir()
            if path.is_file() and path.name != "metadata.json"}


def assert_frozen(root, originals):
    assert all((root / path).read_bytes() == content for path, content in originals.items())


def dataset(owner, job):
    return _read(owner.repo.workspace(job) / "compiled_skill/refund-review/benchmark.json")
