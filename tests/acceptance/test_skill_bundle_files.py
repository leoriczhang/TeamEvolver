"""Run a real example bundle offline, then exercise the transport and immutable archive boundary."""
import base64
import json
import shlex
import subprocess
import sys
import time

import pytest

from session_ingestion.payloads import SessionPayloads
from session_ingestion.push.protocol import client_session_envelope, normalize_session_envelope
from team_skills.config import BundleLimits
from team_skills.evolution.knowledge_units import file_activity
from team_skills.library.bundle import bundle_tree_sha256, read_skill_bundle
from team_skills.library.experience_index import sync_experience_index
from team_skills.library.repository import validate_bundle
from teamevolver.client import bundles, skill_evidence, transcripts
from teamevolver.skill_files import session_events
from teamevolver.tenants.registry import TenantContext, reset_current_tenant, set_current_tenant
from tests.support.paths import REPO_ROOT

NAME = "compare-eval-runs"
NOTE = "experience/task/audit-regressions.md"
SCRIPT = "scripts/compare.py"
REF = "references/pairing.md"


@pytest.fixture
def example(tmp_path, monkeypatch):
    monkeypatch.setenv("TEAMEVOLVER_CLIENT_HOME", str(tmp_path / "profile"))
    files = read_skill_bundle(REPO_ROOT / "examples/skills" / NAME)
    assert files == sync_experience_index(files, files) == validate_bundle(NAME, files, BundleLimits())
    bundles.install("default", tmp_path / "skills", [{
        "name": NAME, "skill_id": "example", "version": 2, "tree_sha256": bundle_tree_sha256(files),
        "files": [{"path": path, "content_b64": base64.b64encode(data).decode()} for path, data in files.items()],
    }])
    root = tmp_path / "skills" / NAME
    (tmp_path / "a.csv").write_text("task_id,result\n01,pass\nB,pass\nC,fail\nD,pass\n")
    (tmp_path / "b.csv").write_text("task_id,result\nC,pass\nB,pass\n01,fail\nE,fail\n")
    return root


def _execute(root):
    t = transcripts.Turn("id", time.time(), str(root), ["比较两版的回退"], "对比完成")
    for key, argv in [
        ("entry", ["cat", "SKILL.md"]), ("method", ["cat", REF]),
        ("search", ["grep", "-rn", "总分持平", "experience/"]), ("technique", ["cat", NOTE]),
        ("compare", [sys.executable, SCRIPT, str(root.parents[1] / "a.csv"), str(root.parents[1] / "b.csv")]),
    ]:
        output = subprocess.run(argv, cwd=root, capture_output=True, check=True, text=True)
        t.call(key, "exec_command", {"cmd": shlex.join(argv)})
        t.result(key, output.stdout)
    t.completed = time.time()
    metrics = json.loads(output.stdout)
    assert metrics["paired"] == 3 and metrics["delta_pp"] == 0
    assert metrics["regressions"] == ["01"] and metrics["fixes"] == ["C"]
    assert metrics["baseline_only"] == ["D"] and metrics["candidate_only"] == ["E"]
    packet = transcripts.envelope("codex", "demo", "tester", [t], known=skill_evidence.observer("default"),
                                  tool_content="omit")
    return client_session_envelope(normalize_session_envelope(packet))


def test_real_tools_produce_distinct_file_evidence_and_independent_counts(example):
    doc = _execute(example)
    events = list(session_events(doc))
    assert {event["event_id"] for event in events} == {"entry", "method", "search", "technique", "compare"}
    assert {event["path"] for event in events} == {"SKILL.md", NOTE, SCRIPT, REF}
    assert "01,pass" not in json.dumps(doc) and str(example) not in json.dumps(doc)
    files = {p: f.decode() for p, f in read_skill_bundle(example).items()}
    summary = file_activity([doc], NAME, files)
    assert {r["path"] for r in summary} == {NOTE, SCRIPT, REF}
    assert sum(r["read"] for r in summary) == 2 and sum(r["execute"] for r in summary) == 1


def test_no_pairs_or_duplicate_keys_never_silently_produce_a_zero_delta(example):
    a, b = (example.parents[1] / f"{label}.csv" for label in "ab")
    b.write_text("task_id,result\nD,unknown\n")
    cmd = [sys.executable, SCRIPT, str(a), str(b)]
    report = json.loads(subprocess.check_output(cmd, cwd=example))
    assert report["delta_pp"] is None and report["unknown"] == ["D"]
    b.write_text("task_id,result\nB,pass\nB,fail\n")
    result = subprocess.run(cmd, cwd=example, capture_output=True, text=True)
    assert result.returncode != 0 and "重复题号" in result.stderr and not result.stdout


@pytest.mark.postgres
def test_executed_bundle_receipts_roundtrip(example, pg_env):
    packet = _execute(example)
    identity = set_current_tenant(TenantContext("alpha"))
    try:
        payloads = SessionPayloads(pg_env.tx)
        ref, _ = payloads.put_session("demo", packet, stage="session-analysis")
        readback = payloads.get_session(ref)
    finally:
        reset_current_tenant(identity)
    assert list(session_events(readback)) == list(session_events(packet))
    assert {row["path"] for row in session_events(readback)} == {"SKILL.md", NOTE, SCRIPT, REF}
