"""Bounded read-only support for DeepSeek Harness's Zstandard JSONL journal."""

import os
import shutil
import stat
import subprocess
import threading

from .local import ClientError


def _executable():
    return next((path for path in (shutil.which("zstd"), "/opt/homebrew/bin/zstd", "/usr/local/bin/zstd")
                 if path and os.path.isfile(path) and os.access(path, os.X_OK)), None)


def read(path, max_bytes, *, first_line=False):
    if not stat.S_ISREG(path.stat().st_mode):
        raise ClientError("DeepSeek Harness journal is not a regular file")
    if not (exe := _executable()):
        raise ClientError("Install zstd to read the DeepSeek Harness journal, or select a plain JSONL export")
    # Use a bounded stream rather than buffering unbounded decoded bytes or writing them to disk.
    with subprocess.Popen([exe, "-dcq", "--memory=64MB", "--", str(path)], stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL) as proc:
        timer = threading.Timer(15, proc.kill)
        timer.daemon = True
        timer.start()
        try:
            if first_line:
                return proc.stdout.readline(max_bytes + 1)
            output = proc.stdout.read(max_bytes + 1)
            if len(output) > max_bytes:
                raise ClientError("DeepSeek Harness journal exceeds the decoded 64 MiB limit")
            if proc.wait() != 0:
                raise ClientError("DeepSeek Harness journal is incomplete or cannot be decompressed")
            return output
        finally:
            timer.cancel()
            if proc.poll() is None:
                proc.kill()
