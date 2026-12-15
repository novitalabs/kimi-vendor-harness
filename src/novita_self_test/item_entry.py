"""Print an external suite's entry point. Never execute it, never score it.

Accuracy belongs to the suite that owns the tasks and the reward computation.
This module resolves a requirement row into the command and environment the
session must run itself, with the credential kept as an indirection so a printed
plan can be pasted into a shell without leaking a key.
"""

from __future__ import annotations

import shlex
import sys
from pathlib import Path
from typing import Any

from .config import ConfigError, ServiceAccess, find_secret, redact, workspace_root
from .contracts import SCHEMA_VERSION
from .requirements import load_documents
from .model_contract import load_profile
from .kvv_policy import policy


def entry_rows(model: str, selectors: list[str] | None, *, root: Path | None = None) -> list[dict[str, Any]]:
    root = (root or workspace_root()).resolve()
    want = {value[len("item:"):] for value in selectors or [] if value.startswith("item:")}
    rows = []
    for document in load_documents(model, root=root):
        for item in document["items"]:
            if want and item["id"] not in want:
                continue
            if item["entry"] != "external":
                continue
            rows.append({"id": item["id"], "requirement": item["requirement"],
                         **({"benchmark": item["benchmark"]} if item.get("benchmark") else {}),
                         "official_result": item.get("official_result"),
                         "method": item.get("method"), "revision": document["document"]["revision"]})
    if want:
        found = {row["id"] for row in rows}
        unknown = sorted(want - found)
        if unknown:
            raise ConfigError("item_not_external",
                              f"item has no external entry point: {', '.join(unknown)}",
                              expected="an item whose entry is 'external'", actual=unknown, path=["select"])
    return rows


# Native task IDs, limits, epochs, data and scorers in both pinned eval.py revisions.
_TASKS = {
    "ocrbench": (16384, 1, "echo840/OCRBench (test)", "ocrbench_scorer"),
    "mmmu": (98304, 1, "MMMU/MMMU_Pro (standard (10 options), test)", "mmmu_pro_scorer"),
    "kimi_toolcall": (32768, 5, "toolcall_benchmark/toolcall_thinking_samples.stable2.jsonl", "kimi_toolcall_scorer"),
    "beam": (65536, 1, "beam/data/beam_1m_{chats.jsonl.gz,questions.jsonl}", "beam_judge.py"),
}


def benchmark_entry(row: dict, service: ServiceAccess, source: str, pin: dict) -> tuple[dict, str | None]:
    spec = row["benchmark"]
    task, effort = spec["task"], spec["effort"]
    cap, epochs, dataset, scorer = _TASKS[task]
    conflicts = []
    if cap != spec["sheet_max_tokens"]:
        conflicts.append("max_tokens")
    if task == "beam":
        conflicts.append("effort omitted by run_eval.sh")
    details = {**spec, "kvv_max_tokens": cap, "parameter_source": source,
               "dataset": dataset, "scorer": scorer, "conflicts": conflicts}
    if source == "sheet" and spec["sheet_max_tokens"] is None:
        # The bundled BEAM generator always sends a cap. Never promise wire omission.
        return details, None
    url = shlex.quote(service.base_url)
    checks = ['cd "${KVV_CHECKOUT:?}"', f'test "$(git rev-parse HEAD)" = {pin["commit"]}',
              'test -z "$(git status --porcelain)"',
              f'echo "{pin["lock_sha256"]}  uv.lock" | sha256sum -c -']
    if task == "beam":
        checks.extend(['test "${JUDGE_API_KEY:+set}" = set', 'test -n "${JUDGE_BASE_URL:?}"',
                       'test "${BEAM_API_KEY:+set}" = set', 'test ! -e "${KVV_OUTPUT:?}/answers.jsonl"',
                       'test ! -e "$KVV_OUTPUT/scores.jsonl"',
                       'echo "878eefe2b90273b52ad1b0ddd29e72568a6b218567c0a8cdba78696099cba2ad  beam/data/beam_1m_chats.jsonl.gz" | sha256sum -c -',
                       'echo "0882ca1ea1dfffa4645463b94c44156277e4da082fb9a1a68ceeca852b4fc2f4  beam/data/beam_1m_questions.jsonl" | sha256sum -c -',
                       'cd beam', 'export KVV_TOKEN_PARAM=max_tokens',
                       f'"$KVV_PYTHON" beam_generate.py --model {shlex.quote(service.served_model)} --base-url {url} '
                       '--concurrency 8 --plain-text --max-tokens 65536 --temperature 1.0 --top-p 0.95 '
                       '--output "$KVV_OUTPUT/answers.jsonl"',
                       '"$KVV_PYTHON" beam_judge.py --answers "$KVV_OUTPUT/answers.jsonl" '
                       '--judge-model kimi-k2.6 --judge-base-url "$JUDGE_BASE_URL" --judge-temperature 1.0 '
                       '--concurrency 10 --output "$KVV_OUTPUT/scores.jsonl"'])
    else:
        limit = spec["sheet_max_tokens"] if source == "sheet" else cap
        argv = ["eval.py", task, "--model", "kimi/" + service.served_model, "--max-tokens", str(limit),
                "--thinking", "--think-mode", service.think_mode, "--thinking-effort", effort, "--stream",
                "--temperature", "1.0", "--top-p", "0.95", "--max-connections", "50", "--epochs", str(epochs)]
        if task == "kimi_toolcall":
            checks.append(f'echo "74ad9838c858c82e1e85926fec6c0f96851ff3d6bb9e425d1f2e8c202c7cd993  {dataset}" | sha256sum -c -')
            argv.extend(["--dataset", dataset])
        checks.extend(['test "${KIMI_API_KEY:+set}" = set', f'export KIMI_BASE_URL={url}',
                       '"${KVV_PYTHON:?}" ' + shlex.join(argv)])
    return details, "( " + " && ".join(checks) + " )"


def render_entry(model: str, selectors: list[str] | None, service: ServiceAccess | None, *,
                 root: Path | None = None, baseline: str = "regression", parameter_source: str = "kvv"
                 ) -> tuple[dict[str, Any], str]:
    root = (root or workspace_root()).resolve()
    if service is not None and service.model_family != model:
        raise ConfigError("model_mismatch", "external entry and service select different contracts")
    profile = load_profile(model, root)
    suites = profile["contract"]["suites"]
    pin = policy(profile, baseline, root) if suites else None
    if service and suites and service.think_mode not in {"kimi", "opensource"}:
        raise ConfigError("arguments_invalid", "KVV requires a supported thinking dialect")
    if parameter_source not in {"kvv", "sheet"}:
        raise ConfigError("arguments_invalid", "unknown benchmark parameter source")
    rows = entry_rows(model, selectors, root=root)
    problems = []
    rendered = []
    for row in rows:
        command = None
        method = row.get("method") or ""
        if method.startswith("KVV:") and method[4:] not in suites:
            raise ConfigError("official_suite_unknown", "suite is not registered for this contract")
        if service is not None and pin and (method.startswith("KVV:") or row.get("benchmark")):
            row.update(baseline=baseline, baseline_state=pin["state"], commit=pin["commit"])
            if row.get("benchmark"):
                row["benchmark"], command = benchmark_entry(row, service, parameter_source, pin)
            else:
                command = build_command(row, service, root)
            if service.headers or not command:
                command = None
                problems.append({"code": "entry_unrepresentable", "expected": None, "actual": None,
                                 "message": "the native entry cannot represent target headers or the requested cap",
                                 "path": ["items", row["id"]]})
        elif service is not None:
            command = build_command(row, service, root) or None
        elif service is None and row["method"]:
            problems.append({"code": "entry_service_access_required",
                             "message": "pass --service-access to resolve the command",
                             "expected": None, "actual": None, "path": ["items", row["id"]]})
        if not service:
            row.pop("benchmark", None)
        rendered.append({**row, "command": command})
    text = "\n".join(row["command"] or "" for row in rendered if row.get("command"))
    if secret := find_secret(rendered):
        raise ConfigError("credential_material_forbidden", secret)
    return redact({
        "schema_version": SCHEMA_VERSION, "kind": "item_entry", "status": "blocked" if problems else "ready",
        "endpoint_requests": 0, "executed": False, "scored": False,
        "model": model, "items": rendered, "problems": problems,
        "env": ({"KIMI_API_KEY": f"<- environment variable {service.api_key_env} for eval.py",
                 "BEAM_API_KEY": f"<- environment variable {service.api_key_env} for BEAM",
                 "KVV_CHECKOUT": "<- absolute path to the selected clean verifier checkout",
                 "KVV_PYTHON": "<- absolute path to the locked verifier Python",
                 "ACCESS": "<- path to the same service-access file",
                 "KVV_OUTPUT": "<- fresh absolute BEAM output directory",
                 "JUDGE_BASE_URL": "<- separately designated judge endpoint for BEAM",
                 "JUDGE_API_KEY": "<- separately bound judge credential variable for BEAM"} if service and suites else {}),
        "warning": "Printed only. This repository does not execute, parse or score this entry; "
                   "the suite's own result is the result.",
    }), text


def build_command(row: dict[str, Any], service: ServiceAccess, root: Path) -> str:
    """Resolve the row's method into a runnable command line.

    Two forms resolve here: a bundled launcher, and a ``KVV:<suite>`` name that
    this repository's own ``suite run`` subcommand accepts. Anything else stays a
    name, not a path this repository may guess at, so it stays unresolved.
    """
    method = row.get("method") or ""
    if method.startswith("KVV:"):
        suite = method[len("KVV:"):]
        return (f"{shlex.quote(_harness_command())} suite run --suite {shlex.quote(suite)} "
                f'--baseline {row["baseline"]} --checkout "$KVV_CHECKOUT" --service-access "$ACCESS" '
                '--python "$KVV_PYTHON" --execute')
    launcher = root / "examples/accuracy-launch.sh"
    if method.startswith("kimi-cli") and launcher.is_file():
        return f'{shlex.quote(str(launcher))} "$ACCESS" "$SMOKE_SCRIPT"'
    return ""


def _harness_command() -> str:
    launcher = Path(sys.executable).parent / "kimi-harness"
    return str(launcher) if launcher.is_file() else "kimi-harness"
