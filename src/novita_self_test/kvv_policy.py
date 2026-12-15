"""Reproducible inputs to the vendor checkout. The sheet tally is independent."""
from __future__ import annotations

import hashlib
import os
import re
from collections import Counter
from pathlib import Path

from .config import ConfigError, canonical_hash, safe_path, strict_json, workspace_root
from .model_contract import read_yaml

BASELINES = ("regression", "certification")
ENVIRONMENT = {
    "KVV_TOKEN_PARAM": "max_tokens",
    "ENABLE_THINKING_EFFORT": "true",
    "WALLE_MAX_TOKENS": "2048",
    "WALLE_SELECTION": "all",
    "WALLE_CASE_DIR": "testdata/walle_validator_cases/validator_cases",
    "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
    "PYTEST_PLUGINS": "xdist.plugin,pytest_rerunfailures,novita_self_test.kvv_observer",
}


def policy(profile: dict, baseline: str, root: Path | None = None) -> dict:
    binding = profile["contract"]
    registry = read_yaml(safe_path(root or workspace_root(), binding["provenance"]))
    try:
        source = registry["sources"][binding["suite_source"]]
        record = source["baselines"][baseline]
        state = record["state"]
        valid = (source["kind"] == "official_suite_checkout"
                 and baseline in BASELINES
                 and source["baselines"]["regression"]["commit"] == source["commit"]
                 and re.fullmatch(r"[0-9a-f]{40}", record["commit"])
                 and (state == "regression" if baseline == "regression" else state in {"candidate", "confirmed"})
                 and all(re.fullmatch(r"[0-9a-f]{64}", h)
                         for h in (source["lock_sha256"], record["dataset_sha256"])))
        for name in [*binding["suites"], "thinking"]:
            c = record["collections"][name]
            valid = (valid and re.fullmatch(r"[0-9a-f]{64}", c["sha256"])
                     and all(type(c[k]) is int and c[k] >= 0 for k in ("nodes", "skipped", "offline"))
                     and c["nodes"] > c["skipped"] + c["offline"])
    except (KeyError, TypeError):
        valid = False
    if not valid:
        raise ConfigError("profile_invalid", "invalid vendor suite baseline or collection manifest")
    return {**record, "name": baseline, "lock_sha256": source["lock_sha256"]}


def inputs(root: Path) -> dict:
    """Digest materialized fixtures, not Git LFS pointers or a clean index alone."""
    try:
        files = {}
        for path in sorted((root / "testdata").rglob("*")):
            if path.is_symlink():
                return {}
            if path.is_file():
                files[path.relative_to(root).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
        lock = (root / "uv.lock").read_bytes()
    except OSError:
        return {}
    return {"dataset_sha256": canonical_hash(files), "lock_sha256": hashlib.sha256(lock).hexdigest()}


def child_environment(root: Path, scratch: Path) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith(
        ("KIMI_", "KVV_", "WALLE_", "PYTEST_", "KVH_", "OPENAI_"))}
    return {**env, **ENVIRONMENT,
            "WALLE_CASE_DIR": str(root / ENVIRONMENT["WALLE_CASE_DIR"]),
            "PYTHONPATH": str(Path(__file__).resolve().parents[1]), "PYTHONNOUSERSITE": "1",
            "PYTHONDONTWRITEBYTECODE": "1", "KVH_HTTP_DIR": str(scratch),
            "TOOL_JSON_REPORT": str(scratch / "tool-call-schema-report.json")}


def parameter_matrix() -> list[list]:
    """Request labels and HTTP expectations only. The upstream suite owns all model assertions."""
    matrix = []
    for mode in ("disabled", "enabled"):
        temperatures = [0.6, 0, 1] if mode == "enabled" else [0.6] * 3
        matrix.append([f"{mode}.default", 200])
        for status, temps, others in ((200, temperatures, (0.95, 0, 0, 1)),
                                      (400, [1.1, 2, -0.1], (0.8, 0.5, 0.5, 2))):
            matrix.extend([f"{mode}.temperature={t:g}", status] for t in temps)
            keys = ("top_p", "presence_penalty", "frequency_penalty", "n")
            matrix.extend([f"{mode}.{k}={v:g}", status] for k, v in zip(keys, others, strict=True))
    return sorted([*matrix, ["tool_name_length=128", 200]])


def service_faults(counts: dict[str, int]) -> int:
    return sum(v for k, v in counts.items() if k in {"transport", "401", "403", "408", "429"} or k.startswith("5"))


def observations(scratch: Path) -> dict:
    """Read transport counters, parameter labels and package versions from pytest workers."""
    counts = Counter()
    parameters = []
    versions = None
    complete = True
    for path in sorted(scratch.glob("worker-*.json")):
        try:
            row = strict_json(path.read_text(), reject_duplicates=True)
            if (versions is not None and versions != row["versions"]) or not row["versions"]:
                complete = False
            versions = row["versions"]
            parameters.extend(row.get("parameters", []))
            for key, count in row["counts"].items():
                if not re.fullmatch(r"[1-5]\d\d|transport", key) or type(count) is not int or count < 0:
                    raise ValueError
                counts[key] += count
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            complete = False
    return {"statuses": dict(sorted(counts.items())), "service_faults": service_faults(counts),
            "parameters": sorted(parameters),
            "observed": bool(counts) and complete, "versions": versions or {}}
