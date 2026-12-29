#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

VERIFY_WORK="$(mktemp -d "${TMPDIR:-/tmp}/te-verify.XXXXXX")"
trap 'rm -rf "$VERIFY_WORK"' EXIT

# Select files up front so local checks avoid importing the entire suite.
if [[ "${1:-}" == "--quick" ]]; then
  shift
  python -m pytest -q --tb=short -rs --basetemp="$VERIFY_WORK/pytest" -o "cache_dir=$VERIFY_WORK/pytest-cache" \
    tests/contracts/test_dependencies.py \
    tests/platform/runtime/test_queue.py \
    tests/platform/runtime/test_tenant_isolation.py \
    tests/client/test_http.py \
    tests/session_ingestion/test_pipeline.py \
    tests/session_ingestion/test_skill_versions.py \
    tests/session_ingestion/test_projections.py \
    tests/skills/test_evolution_parallel.py \
    tests/skills/test_ma_evidence_range.py \
    tests/skills/test_consumed_history.py \
    tests/skills/test_evolution_pg.py::test_evolution_worker_creates_candidate_and_consumes_once \
    tests/skills/test_evolution_pg.py::test_runtime_failure_blocks_automatic_publication \
    tests/ma/test_replay_freeze.py \
    tests/ma/test_validation_connection.py \
    tests/replay/test_candidate_source_datasets.py \
    tests/replay/test_candidate_sampling.py \
    tests/replay/test_release_selection.py \
    tests/replay/test_execution_provenance.py \
    tests/memory/test_aggregation_staging.py \
    tests/miner/skill_miner/test_mining_dataset_format.py \
    tests/miner/knowledge_miner/test_workspace_pg.py::test_upload_retry_uses_persistent_file_checkpoints \
    tests/acceptance/test_system_pg.py::test_session_payloads_survive_restart_and_all_stages_preserve_analysis \
    "$@"
  exit 0
fi

export PYTHONPYCACHEPREFIX="$VERIFY_WORK/pycache"

python -m compileall teamevolver team_skills team_memory team_miner team_replay team_ma session_ingestion tests

if ! python - <<'PY' >/dev/null 2>&1
import pytest  # noqa: F401
PY
then
  echo "[verify] pytest is required; install the dev dependencies first" >&2
  exit 1
fi
python -m pytest -o "cache_dir=$VERIFY_WORK/pytest-cache"

if ! command -v npm >/dev/null 2>&1; then
  echo "[verify] npm is required" >&2
  exit 1
fi
if [ ! -d web-ui/node_modules ]; then
  echo "[verify] web-ui dependencies are missing; run npm --prefix web-ui ci" >&2
  exit 1
fi

mkdir -p "$VERIFY_WORK/home" "$VERIFY_WORK/npm-cache" "$VERIFY_WORK/npm-logs"
HOME="$VERIFY_WORK/home" \
  npm_config_cache="$VERIFY_WORK/npm-cache" \
  npm_config_logs_dir="$VERIFY_WORK/npm-logs" \
  npm --prefix web-ui test
HOME="$VERIFY_WORK/home" \
  npm_config_cache="$VERIFY_WORK/npm-cache" \
  npm_config_logs_dir="$VERIFY_WORK/npm-logs" \
  npm --prefix web-ui run build
