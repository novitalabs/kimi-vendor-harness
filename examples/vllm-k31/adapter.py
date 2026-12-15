#!/usr/bin/env python3
"""Invoke only the test entry point and strip libtest's prose from JSONL."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys


def main():
    root = Path(__file__).resolve().parent
    meta = json.loads((root / "manifest.json").read_bytes())
    for name, key in (("probe", "binary_sha256"), ("adapter", "adapter_sha256")):
        if hashlib.sha256((root / name).read_bytes()).hexdigest() != meta[key]:
            raise SystemExit("test adapter identity changed")
    result = subprocess.run([str(root / "probe"), "--exact", "--nocapture",
                             "routes::openai::chat_completions::kvh_probe::observe"],
                            stdin=sys.stdin.buffer, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    if result.returncode or b"1 passed;" not in result.stdout:
        raise SystemExit("offline probe failed")
    for line in result.stdout.splitlines():
        if line.startswith(b"KVH_JSON\t"):
            row = json.loads(line.split(b"\t", 1)[1])
            row["producer"] = meta
            print(json.dumps(row, allow_nan=False, separators=(",", ":")))


if __name__ == "__main__":
    main()
