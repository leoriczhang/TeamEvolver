from __future__ import annotations

import copy
import json

import httpx
from starlette.exceptions import HTTPException

from team_miner.skill_miner import bounded_compile_plan as planning
from team_miner.skill_miner.ov_case_batch_orchestration import CASE_BATCH_STAGE
from team_miner.skill_miner.ov_staged_orchestration import OvStagedOrchestrationMixin
from tests.miner.skill_miner.fixtures import build_document
from tests.miner.skill_miner.support.host import AdmissionMixin
from tests.miner.skill_miner.support.ov_staged_orchestration import FakeCompile, Owner, start


class BatchFake(FakeCompile):
    def __init__(self):
        super().__init__()
        self.batches = []
        self.break_slots = {}
        self.duplicate = False
        self.same_key_503 = False
        self.deferred_slots = set()
        self.crosspacket = False
        self.extra = False
        self.input_extras = {}

    async def request(self, account, method, path, **kwargs):
        request = kwargs.get("json", {})
        if path == "/api/v1/fs/ls":
            params = kwargs["params"]
            assert params["output"] == "original" and params["recursive"] == "false"
            assert params["show_all_hidden"] == "false"
            prefix = params["uri"].rstrip("/") + "/"
            entries = {}
            for uri in [*self.contents, *self.input_extras, *self.directories]:
                if not uri.startswith(prefix):
                    continue
                relative = uri[len(prefix):]
                name = relative.split("/", 1)[0]
                is_dir = "/" in relative or uri in self.directories
                if not is_dir and name.startswith("."):
                    continue
                entries[prefix + name] = {"uri": prefix + name, "name": name, "isDir": is_dir}
            rows = sorted(entries.values(), key=lambda row: (not row["isDir"], row["name"].lower(), row["name"]))
            return rows[params["offset"]:params["offset"] + params["node_limit"]]
        if (method != "POST" or path != "/api/v1/compile"
                or "/stages/case_batch-" not in request["from"][0]):
            return await super().request(account, method, path, **kwargs)
        key = kwargs["extra_headers"]["Idempotency-Key"]
        self.calls.append((key, copy.deepcopy(request)))
        if any(uri not in self.directories for uri in request["from"]):
            raise HTTPException(422, "Compile source must be a directory")
        assert len(request["from"]) == 1
        if self.same_key_503:
            self.same_key_503 = False
            raise HTTPException(503, "Temporary admission failure")
        if key in self.accepted:
            task_id, previous = self.accepted[key]
            assert previous == request
        else:
            task_id = "cmp_batch_" + str(len(self.accepted))
            self.accepted[key] = (task_id, copy.deepcopy(request))
            prefix = request["from"][0] + "/"
            packets = [json.loads(self.contents[uri]) for uri in sorted(self.contents)
                       if uri.startswith(prefix) and not uri.rsplit("/", 1)[-1].startswith(".")]
            self.batches.append(copy.deepcopy(packets))
            self.tasks[task_id] = {
                "task_id": task_id,
                "status": "completed",
                "meta": {"pipeline": {"warnings": ["Partial output"], "errors": []}},
            }
            for packet in packets:
                controls = packet["derived_controls"]
                ordinal = int(packet["output_path"].split("-")[-1].split(".")[0])
                failures = self.break_slots.get(ordinal, [])
                failure = failures.pop(0) if failures else ""
                if failure == "missing":
                    continue
                case = build_document(controls["skill_name"], [{"query": "Fixture"}])["cases"][0]
                case["case_id"] = controls["case_id"]
                case["query"] = "针对原文检查此独立边界场景 " + controls["coverage_dimension"] + controls["case_id"]
                if self.duplicate or failure == "duplicate":
                    case["query"] = "所有批内请求完全相同场景"
                case["provenance"]["session_ids"] = controls["allowed_source_refs"]
                if self.crosspacket or failure == "foreign":
                    case["provenance"]["session_ids"] = ["viking://unassigned/foreign.md"]
                if failure == "invalid":
                    case["checks"] = case["checks"][:1]
                if ordinal in self.deferred_slots:
                    case = {
                        "schema_version": planning.DEFERRED_SCHEMA,
                        "reason": "原文缺完整条件",
                        "source_refs": controls["allowed_source_refs"],
                    }
                self.contents[request["to"] + "/" + packet["output_path"]] = json.dumps(case)
            if self.extra:
                self.contents[request["to"] + "/unexpected.json"] = "{}"
        if self.lose_ack:
            self.lose_ack = False
            raise httpx.ReadTimeout("Lost batch ACK after acceptance")
        return {"task_id": task_id}


class BatchOwner(AdmissionMixin, OvStagedOrchestrationMixin):
    """Use the actual production mixin defaults; delegate only inert repository/transport fixtures."""

    def __init__(self, root):
        self.fixture = Owner(root)
        self.fixture.ov = BatchFake()
        self.repo, self.ov = self.fixture.repo, self.fixture.ov

    def __getattr__(self, name):
        return getattr(self.fixture, name)


async def to_batch(owner):
    job = await start(owner, count=12)
    while True:
        _, state = await owner._staged_load(job)
        if state.get("current", {}).get("stage") == CASE_BATCH_STAGE:
            return job
        job = await owner._advance_staged_round(job, owner.ov.tasks[job["ov_task_id"]])
