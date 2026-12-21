"""Build an offline JSONL adapter from a local, explicitly pinned vLLM Rust tree."""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import tempfile


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True, type=Path, help="local vllm-int Git repository")
    parser.add_argument("--revision", required=True, help="full Git commit SHA")
    parser.add_argument("--out", required=True, type=Path, help="new directory outside the checkout")
    args = parser.parse_args()
    os.umask(0o077)
    revision = args.revision
    if not re.fullmatch("[0-9a-f]{40}", revision):
        parser.error("supply a full lowercase Git commit")

    def git(*argv: str) -> bytes:
        return subprocess.check_output(["git", "-C", str(args.repo), *argv],
                                       env={**os.environ, "GIT_NO_LAZY_FETCH": "1", "GIT_ALLOW_PROTOCOL": "file"})

    if git("rev-parse", revision + "^{commit}").decode().strip() != revision:
        parser.error("the requested object must be a commit")
    tree = git("rev-parse", revision + ":rust").decode().strip()
    out = args.out.resolve()
    here = Path(__file__).resolve().parent
    if out.is_relative_to(args.repo.resolve()) or out.is_relative_to(here.parents[1]):
        parser.error("build outside both repositories")
    out.mkdir(parents=True, exist_ok=False)
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        root = Path(tmp)
        with tarfile.open(fileobj=io.BytesIO(git("archive", tree))) as tar:
            tar.extractall(root, filter="data")
        route = root / "src/server/src/routes/openai/chat_completions.rs"
        shutil.copyfile(here / "probe.rs", route.parent / "chat_completions/kvh_probe.rs")
        with route.open("a") as f:
            f.write("\n#[cfg(test)]\nmod kvh_probe;\n")
        env = {**os.environ, "CARGO_NET_OFFLINE": "true", "CARGO_INCREMENTAL": "0",
               "CARGO_PROFILE_DEV_DEBUG": "0", "CARGO_PROFILE_TEST_DEBUG": "0"}
        proc = subprocess.run(["cargo", "test", "--locked", "--offline", "--lib", "-p", "vllm-server",
                               "--no-run", "--message-format=json-render-diagnostics"],
                              cwd=root, env=env, stdout=subprocess.PIPE, check=True)
        rows = (json.loads(line) for line in proc.stdout.splitlines())
        binary, = [p["executable"] for p in rows if p.get("executable") and p["target"]["name"] == "vllm_server"]
        shutil.copy2(binary, out / "probe")
        shutil.copy2(here / "adapter.py", out / "adapter")
        (out / "adapter").chmod(0o700)
        manifest = {"revision": revision, "rust_tree": tree, "cargo_lock_sha256": sha(root / "Cargo.lock"),
                    "probe_source_sha256": sha(here / "probe.rs"), "binary_sha256": sha(out / "probe"),
                    "adapter_sha256": sha(out / "adapter"), "tokenizer": "test-bytes",
                    "sampling_hints": "empty", "variant": "kimi_k31"}
        (out / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    print(out / "adapter")


if __name__ == "__main__":
    main()
