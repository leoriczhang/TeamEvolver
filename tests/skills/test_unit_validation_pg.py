"""Explicit per-note A/B must reach the Worker and stay controlled throughout release."""
import base64

import pytest

from team_skills.config import BundleLimits
from team_skills.handlers import register_handlers
from team_skills.library.repository import SkillLibraryRepository
from teamevolver.config_runtime import ConfigRepository
from teamevolver.runtime.services import build_services
from teamevolver.runtime.worker import process_once
from tests.support.app import H, _login, _pod
from tests.support.candidates import candidate
from tests.support.postgres import _run
from tests.support.skills import _skill_md


@pytest.mark.postgres
@pytest.mark.parametrize("passed", [True, False])
def test_explicit_ab_on_one_note_is_not_downgraded(pg_env, tmp_path, monkeypatch, passed):
    library = SkillLibraryRepository(pg_env.tx)
    entry = _skill_md("demo", "For optional techniques, see `experience/`.")
    path = "experience/stage/sizes.md"
    base = {"SKILL.md": entry, path: b"# Sizes\nRead the draft."}
    changed = b"# Sizes\nRead the exported file."
    _run(pg_env, "default", lambda conn: library.commit_bundle(
        conn, tenant_id="default", name="demo", bundle=base, mutation_id="unit-seed", limits=BundleLimits(),
    ))
    calls = []

    async def replay(job, config):
        assert job["validation_method"] == "full_ab"
        calls.append(job["job_id"])
        verdict = "accept" if passed else "reject"
        return {"validation_method": "full_ab", "ab_completed": 1, "runtime_gate": {"status": "passed"},
                "verdict": verdict, "ab_verdict": verdict,
                "comparison": {"winner": "candidate" if passed else "baseline"}}

    services = build_services(role="worker", tx=pg_env.tx, handlers=register_handlers(),
                              extras={"config_repo": ConfigRepository(pg_env.tx), "skill_replay": replay})
    with _pod(pg_env, tmp_path, monkeypatch, pod="file-replay") as client:
        _login(client, bootstrap=True)
        staged = client.post("/api/skills/demo/files", headers=H, json={
            "files": [{"path": path, "content_b64": base64.b64encode(changed).decode()}],
        })
        assert staged.status_code == 200, staged.text
        cid = staged.json()["candidate_id"]
        url = f"/api/skill-candidates/{cid}"
        for expected, method in enumerate(["auto", "full_ab", "auto"]):
            task = client.post(url + "/evaluate", headers=H, json={"validation_method": method})
            assert task.status_code == 202, task.text
            pg_env.tx.pool.run(process_once(services, owner_id="evaluate-note", kinds=["skill.validate"]))
            assert len(calls) == expected
            assert candidate(pg_env, cid)["evaluation"]["validation_method"] == (
                "full_ab" if expected else "experience_only")
        commit = client.post(url + "/validate", headers=H, json={"mode": "auto", "candidate_revision": 1})
        if passed:
            assert commit.status_code == 202, commit.text
            pg_env.tx.pool.run(process_once(services, owner_id="publish-note", kinds=["skill.validate"]))
            assert candidate(pg_env, cid)["status"] == "published"
        else:
            assert commit.status_code == 409 and candidate(pg_env, cid)["status"] == "open"
    _, current = _run(pg_env, "default", lambda conn: library.read_current_bundle(conn, "demo"))
    assert current == ({**base, path: changed} if passed else base)
