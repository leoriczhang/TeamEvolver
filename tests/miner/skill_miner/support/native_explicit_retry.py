"""An explicit administrator action authorizes one independent budget, never implicit renewal."""

import hashlib
import uuid


def authorization(job):
    return {"action": "retry_with_new_budget", "request_id": str(uuid.uuid4()),
            "expected_task_id": job["ov_task_id"], "budget_seconds": job["runtime_timeout_seconds"],
            "authorized_by": "reviewer"}


def hashes(root):
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in root.rglob("*") if p.is_file() and p.name not in {"job.json", "run.log"}}
