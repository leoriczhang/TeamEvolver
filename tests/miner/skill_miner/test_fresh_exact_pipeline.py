"""Run the public fresh profile through extraction, planning, review, body, Cases and two rounds.

Only Native model responses are inert. No host phase, scope, routing or materialization is replaced.
"""


import pytest

from team_miner.skill_miner import deferred_evidence_review as review
from team_miner.skill_miner.evidence_quote_units import QUOTE_STAGE
from team_miner.skill_miner.ov_compile_mining import SKILL_BODY, utc_now
from team_miner.skill_miner.ov_round_orchestration import OvRoundOrchestrationMixin
from team_miner.skill_miner.ov_staged_orchestration import _read
from team_miner.skill_miner.routing_recovery import ERROR, prepare_recovery
from team_miner.skill_miner.source_scope import _prepare_local_source_routing
from tests.miner.skill_miner.support.fresh_exact_pipeline import FreshOwner, run
from tests.miner.skill_miner.support.source_unit_extraction import POLICY


@pytest.mark.asyncio
async def test_public_fresh_exact_profile_completes_two_rounds_and_twelve_cases_without_scope_injection(tmp_path):
    owner = FreshOwner(tmp_path, rounds=2)
    job, entries = owner.new()
    first = await run(owner, await owner._prepare_staged_round(job, SKILL_BODY, entries, POLICY, ""), 1)
    assert first["status"] == "running", first.get("error")
    second = owner.repo.prepare_automatic_next_round(first["job_id"])
    entries = await OvRoundOrchestrationMixin._freeze_round_inputs(owner, second, staged=True)
    owner.ov.directories.add(second["source_snapshot"].rsplit("/", 1)[0])
    second = owner.repo.update_job(second["job_id"], input_manifest=str(
        owner.repo._job_dir(second["job_id"]) / "round_inputs/round-2/manifest.json"))
    final = await run(owner, await owner._prepare_staged_round(second, SKILL_BODY, entries, POLICY, ""), 2)
    assert final["status"] == "succeeded", final.get("error")
    assert final["candidate_count"] == 1 and len(final["skipped_checkpoints"]) == 2
    assert not final["checkpoint_history"] and not final["supplements"]
    assert {"extract", "workflow_partition", "workflow_metadata", "identity_group", "skill_section",
            "evaluation", "case"} <= set(owner.ov.stages)
    for number in (1, 2):
        compiled = owner.repo._job_dir(final["job_id"]) / f"rounds/round-{number}/output/compiled_skill"
        folders = list(compiled.iterdir())
        assert len(folders) == 1
        folder = folders[0]
        assert len(_read(folder / "benchmark.json")["cases"]) == 12
        assert "另加40分钟必须再次征得客户同意" in (folder / "SKILL.md").read_text()
        review_root = owner.repo._job_dir(final["job_id"]) / f"round_inputs/round-{number}/staged"
        assert _read(review_root / "evidence-review/manifest.json")["proposal_indexes"] == []
        assert not list((review_root / "children").glob("evidence_review*"))


@pytest.mark.asyncio
async def test_recover_real_old_ownership_failure_without_reextracting_or_replanning(tmp_path, monkeypatch):
    owner = FreshOwner(tmp_path)
    job, entries = owner.new()

    def old_prepare(root, count):
        return _prepare_local_source_routing(root, _read(root / "state.json"))

    with monkeypatch.context() as old:
        old.setattr(review, "_prepare_review", old_prepare)
        with pytest.raises(ValueError, match=ERROR):
            await run(owner, await owner._prepare_staged_round(job, SKILL_BODY, entries, POLICY, ""), 1)
    # The production bridge records this local boundary exception as a failed parent task.
    failed = owner.repo.update_job(job["job_id"], status="failed", error=ERROR, finished_at=utc_now(),
                                   ov_status="completed")
    assert failed["status"] == "failed" and failed["error"] == ERROR
    failed = owner.repo.update_job(failed["job_id"], ov_status="completed")
    root, state = await owner._staged_load(failed)
    immutable = {path: path.read_bytes() for folder in ("children", "units", "workflow-planning", "catalog")
                 for path in (root / folder).rglob("*") if path.is_file()}
    calls = list(owner.ov.stages)
    prepare_recovery(root, state, failed, apply=True)
    assert owner.repo.public_job(failed)["can_resume"]
    recovered = owner.repo.resume_identity_failure(failed["job_id"])
    recovered = await owner._resume_staged_round(recovered)
    final = await run(owner, recovered, 1)
    assert final["status"] == "succeeded", final.get("error")
    assert all(path.read_bytes() == content for path, content in immutable.items())
    for stage in ("extract", "workflow_partition", "workflow_metadata"):
        assert owner.ov.stages.count(stage) == calls.count(stage)


@pytest.mark.asyncio
async def test_fresh_profile_with_real_deferrals_reviews_exact_quotes_then_completes_body_and_cases(tmp_path):
    owner = FreshOwner(tmp_path, documents=1, mode="auto")
    owner.ov.defer_metadata = True
    job, entries = owner.new()
    final = await run(owner, await owner._prepare_staged_round(job, SKILL_BODY, entries, POLICY, ""), 1)
    assert final["status"] == "succeeded", final.get("error")
    assert QUOTE_STAGE in owner.ov.stages and final["candidate_count"] == 1
    root, state = await owner._staged_load(final)
    assert state["evidence_review_complete"]
    results = [_read(path) for path in (root / "evidence-review/results").glob("*.json")]
    assert results and all(row["source_unit_review_protocol"] == "te-exact-source-review.v1" for row in results)
    dataset = list((owner.repo.workspace(final) / "compiled_skill").glob("*/benchmark.json"))
    assert len(dataset) == 1 and len(_read(dataset[0])["cases"]) == 12
