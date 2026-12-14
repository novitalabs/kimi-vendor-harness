"""Run the vendor's own acceptance suites from a pinned checkout.

The endpoint cases in `eval/<stage>/` are this repository's own regression
surface. They are adapted, not authoritative. Some official acceptance rows are
only answerable by Moonshot's own suite, which lives in a separate checkout with
its own heavy environment. This module does not reimplement those tests and does
not score them: it invokes that checkout, reads pytest's own counts, and reports
them next to the official number so the two can be compared.

Two rules follow from that:

* The credential never reaches argv. `pytest` writes its command line to the
  process table, so the key travels through the `KIMI_API_KEY` environment
  variable that the suite already reads.
* Nothing here runs without `--execute`, and a run is bounded by a timeout and
  an output cap. Reading counts is not a pass claim: `match` means the official
  suite produced the official counts, no more.
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path
from typing import Any

from .config import ConfigError, ServiceAccess, canonical_hash, redact
from .model_contract import DEFAULT_MODEL, identity, load_profile
from .protocols import check_mode, resolve_protocol
from .contracts import SCHEMA_VERSION, issue

# `official` is copied from the accuracy sheet (cPoUBI), not inferred.
#
# `args` is the checkout's own documented invocation, copied from its README.
# Those flags are not cosmetic: `--thinking` changes the request body from
# `thinking:{type:disabled}` to `enabled`, and `--reruns` decides whether a
# sampled failure counts. Running a suite with different flags measures a
# different thing, so the official spelling is pinned here rather than left to
# whatever the caller remembers to pass.
OFFICIAL_SUITES: dict[str, dict[str, Any]] = {
    "k3-features": {
        "target": "tests/k3_features",
        "official": {"passed": 112, "skipped": 8},
        "official_result": "112 Pass，8 skipped",
        "title": "K3.1 new feature 用例组",
        "args": ["-ra", "-v"],
    },
    "prompt-tokens": {
        "target": "tests/prompt_tokens",
        "official": {"passed": 75, "skipped": 0},
        "official_result": "75 Pass",
        # The checkout's case set grows between revisions. A count that does not
        # match the sheet is reported as a mismatch, never silently accepted:
        # the sheet is the acceptance baseline, the checkout is the runner.
        "official_note": "case set is pinned by checkout; a revision that adds cases changes the count",
        "title": "Prompt tokens 用例组",
        "args": ["-ra", "-v"],
        # These断言 a Mock client and never open a socket. They belong in the
        # official tally, but a reader who takes `passed` as endpoint coverage is
        # misled, so they are declared and counted separately.
        "offline": ["test_prompt_tokens.py::test_prompt_token_tolerance_boundaries",
                    "test_prompt_tokens.py::test_prompt_token_groundtruth_accepts_reference_usage"],
    },
    "params": {
        "target": "tests/params",
        "official": {"passed": 19, "skipped": 0},
        "official_result": "19 Pass",
        "title": "Params 用例组",
        "args": ["-v"],
    },
    "tool-call-json-schema": {
        "target": "tests/tool_call_json_schema",
        "official": {"passed": 490, "skipped": 0},
        "official_result": "490 Pass",
        "title": "Tool call JSON schema 用例组",
        "args": ["-n", "4", "--thinking", "--reruns", "3", "--reruns-delay", "2", "-ra", "-v"],
        "official_note": "official invocation runs with --thinking; without it the request is "
                         "sent disabled and the suite measures a different contract",
    },
}

MAX_OUTPUT_BYTES = 4 * 1024 * 1024
DEFAULT_TIMEOUT = 3600.0
_COUNT_RE = re.compile(r"(\d+)\s+(passed|failed|skipped|error|errors|xfailed|xpassed)")


CATALOG_FIELDS = ("target", "official", "official_result", "official_note", "title", "args")


def load_suite_report(path: Path) -> dict[str, Any]:
    """Read a report this layer wrote earlier. Anything else is refused.

    The relay is only trustworthy if it carries a report this module produced:
    a hand-written object could claim any verdict, so the kind is checked and
    the payload is validated against the same contract before it is relayed.
    """
    import json

    from .contracts import validate_contract

    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ConfigError("official_suite_report_invalid",
                          f"cannot read suite report: {path}") from exc
    if not isinstance(value, dict) or value.get("kind") != "official_suite":
        raise ConfigError("official_suite_report_invalid",
                          "a suite report must have kind 'official_suite'",
                          expected="official_suite", actual=(value or {}).get("kind"), path=["suite_report"])
    validate_contract(value, "official-suite.schema.json")
    return value


def suite_rows(model: str = DEFAULT_MODEL) -> list[dict[str, Any]]:
    """The catalog row, field by field.

    Spreading the definition would leak whatever a future key happens to be and
    fail the catalog contract at the caller; naming the fields keeps the
    contract and the output in step.
    """
    enabled = load_profile(model)["contract"]["suites"]
    return [{"suite": name, **{key: definition[key] for key in CATALOG_FIELDS if key in definition}}
            for name, definition in OFFICIAL_SUITES.items() if name in enabled]


def load_suite(name: str) -> dict[str, Any]:
    if name not in OFFICIAL_SUITES:
        raise ConfigError("official_suite_unknown",
                          f"unknown official suite: {name}",
                          expected=sorted(OFFICIAL_SUITES), actual=name, path=["suite"])
    return {"suite": name, **OFFICIAL_SUITES[name]}


def parse_counts(output: str) -> dict[str, int]:
    """Read pytest's own tally from its summary line.

    Only the final summary is trusted: a per-test line such as
    `test_x.py::test_y PASSED` must not be counted as a result total.
    """
    counts: dict[str, int] = {}
    for line in reversed([line.strip() for line in output.splitlines() if line.strip()]):
        if not _COUNT_RE.search(line):
            continue
        found = {(kind.rstrip("s") if kind.startswith("error") else kind): int(number)
                 for number, kind in _COUNT_RE.findall(line)}
        if found:
            counts = found
            break
    if not counts:
        raise ConfigError("official_suite_output_unparsable",
                          "cannot read a pytest summary from the suite output",
                          expected="a line such as '112 passed, 8 skipped'", actual=output[-400:],
                          path=["suite", "output"])
    return counts


def build_command(checkout: Path, definition: dict[str, Any], service: ServiceAccess,
                  python: str = "python", extra: list[str] | None = None) -> list[str]:
    """Resolve the suite invocation. The key stays out of argv on purpose.

    `-o addopts=` clears whatever the checkout sets for itself. KVV ships
    `addopts = "-q"`, and a second `-q` on top of it silences the final tally
    line that this module reads. Counting is this module's only job, so the
    output format is pinned here rather than inherited. Extra pytest flags
    cannot replace the target that the report will be bound to.
    """
    if any(arg.split("=", 1)[0] in {"--base-url", "--smoke-model", "--think-mode"} for arg in extra or []):
        raise ConfigError("official_suite_report_invalid", "suite extras cannot override the bound service or dialect")
    argparse = [python, "-m", "pytest", definition["target"], "-o", "addopts=",
                "--base-url", service.base_url,
                "--smoke-model", service.served_model,
                "--think-mode", service.think_mode]
    return [*argparse, *definition.get("args", []), *(extra or [])]


def check_checkout(checkout: Path, definition: dict[str, Any]) -> Path:
    root = checkout.resolve()
    target = root / definition["target"]
    if not target.is_dir():
        raise ConfigError("official_suite_checkout_invalid",
                          f"checkout does not contain {definition['target']}",
                          expected=str(target), actual=str(root), path=["checkout"])
    return root


def _git(args: list[str], *, cwd: Path):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, timeout=10, check=False)


def checkout_revision(root: Path) -> str | None:
    """The commit the checkout is at, when it is a Git tree.

    A count only means something next to the revision that produced it: the
    vendor adds cases between revisions, and an unpinned number invites a
    comparison that was never valid. Absent Git metadata stays `None` rather
    than being guessed.
    """
    try:
        completed = _git(["rev-parse", "HEAD"], cwd=root)
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode != 0:
        return None
    revision = completed.stdout.decode("utf-8", errors="replace").strip()
    return revision or None


def collect_breakdown(root: Path, definition: dict[str, Any],
                       python: str = "python") -> dict[str, int] | None:
    """How many collected tests actually reach the endpoint. Zero traffic.

    `--collect-only` is free and it answers the only question a count alone
    cannot: whether `passed` describes the deployment or the suite's own Mock.
    """
    argv = [python, "-m", "pytest", definition["target"], "-o", "addopts=", "-q", "--collect-only"]
    try:
        completed = subprocess.run(argv, cwd=root, capture_output=True, timeout=120, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    text = (completed.stdout + completed.stderr).decode("utf-8", errors="replace")
    match = re.search(r"(\d+)\s+tests? collected", text)
    if not match:
        return None
    declared = definition.get("offline") or []
    node_ids = [line.strip() for line in text.splitlines() if "::" in line]
    offline = sum(1 for node in node_ids if any(name in node for name in declared))
    return {"collected": int(match.group(1)), "offline": offline,
            "endpoint": int(match.group(1)) - offline}


def deselect_args(definition: dict[str, Any]) -> list[str]:
    """Deselect the declared offline tests, for the endpoint-only view."""
    args: list[str] = []
    for name in definition.get("offline") or []:
        args += ["--deselect", f"{definition['target']}/{name}"]
    return args


_POINTER_RE = re.compile(r"^version https://git-lfs\.github\.com/spec/v1$", re.MULTILINE)


def unfetched_lfs(root: Path) -> list[str]:
    """Case files still holding a Git LFS pointer instead of their content.

    KVV keeps its case data in LFS, so a checkout that never ran `git lfs pull`
    still has the right directory layout and the right test files — it just
    collects fewer tests, and every count then reads low for a reason that has
    nothing to do with the deployment. Checking for the pointer is cheap and it
    turns a confusing count mismatch into a named precondition.
    """
    stragglers = []
    for path in sorted((root / "testdata").rglob("*")):
        if not path.is_file() or path.stat().st_size > 1024:
            continue
        try:
            if _POINTER_RE.search(path.read_text(encoding="utf-8", errors="replace")):
                stragglers.append(str(path.relative_to(root)))
        except OSError:
            continue
    return stragglers


def run_suite(name: str, *, checkout: Path, service: ServiceAccess, execute: bool = False,
              python: str = "python", extra: list[str] | None = None,
              timeout: float = DEFAULT_TIMEOUT,
              endpoint_only: bool = False) -> dict[str, Any]:
    """Invoke the suite and report its own counts beside the official number.

    `endpoint_only` deselects the declared offline tests. It is a diagnostic
    view, not the official invocation, so the report says which mode produced
    the numbers instead of quietly presenting one as the other.
    """
    definition = load_suite(name)
    profile = load_profile(service.model_family)
    if name not in profile["contract"]["suites"]:
        raise ConfigError("official_suite_unknown", f"{name} is not bound to {service.model_family}")
    check_mode(resolve_protocol(profile["authority"]["stream_protocol"]), service.think_mode)
    root = check_checkout(checkout, definition)
    stragglers = unfetched_lfs(root)
    run_extra = [*(extra or []), *(deselect_args(definition) if endpoint_only else [])]
    command = build_command(root, definition, service, python=python, extra=run_extra)
    report: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION, "kind": "official_suite", "suite": name, "title": definition["title"],
        "contract": identity(service.model_family), "service_sha256": canonical_hash(service.public_dict()),
        "target": definition["target"], "checkout": str(root), "command": command,
        "revision": checkout_revision(root),
        "official": definition["official"], "official_result": definition["official_result"],
        "official_note": definition.get("official_note"),
        "executed": execute, "counts": None, "exit_code": None, "match": None,
        "collected": None, "comparable": None,
        "mode": "endpoint_only" if endpoint_only else "official", "breakdown": None,
        "endpoint_requests": None, "unfetched_lfs": stragglers,
        "note": "Counts come from the official suite itself; this repository does not score it. "
                "endpoint_requests is unknown because the suite owns its own traffic.",
    }
    if stragglers:
        # A low count from an unfetched checkout measures the checkout, not the
        # deployment. Refuse rather than run and report a misleading number.
        report.update(status="failed", executed=False,
                      problems=[issue("official_suite_lfs_unfetched",
                                      "checkout holds Git LFS pointers; run `git lfs pull` in it",
                                      expected="case files with content", actual=stragglers[:20],
                                      path=["checkout"])])
        return redact(report)
    if not execute:
        report.update(status="blocked",
                      problems=[issue("official_suite_authorization_required",
                                      "pass --execute to run the official suite",
                                      expected=True, actual=False, path=["suite"])])
        return redact(report)
    report["breakdown"] = collect_breakdown(root, definition, python=python)
    environment = {**os.environ}
    if secret := service.credential():
        # pytest echoes its argv into the process table; the key goes through
        # the environment the suite already reads.
        environment["KIMI_API_KEY"] = secret
    try:
        completed = subprocess.run(command, cwd=root, env=environment, capture_output=True,
                                   timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        report.update(status="failed",
                      problems=[issue("official_suite_timeout", "suite exceeded its time limit",
                                      expected=timeout, actual=None, path=["suite", "timeout"])])
        return redact(report)
    output = (completed.stdout + completed.stderr)[-MAX_OUTPUT_BYTES:].decode("utf-8", errors="replace")
    report["exit_code"] = completed.returncode
    try:
        counts = parse_counts(output)
    except ConfigError as exc:
        report.update(status="failed", tail=output[-2000:],
                      problems=[issue(exc.code, str(exc), path=["suite", "output"])])
        return redact(report)
    report["counts"] = counts
    expected = definition["official"]
    collected = sum(counts.values())
    official_total = sum(expected.values())
    report["collected"] = collected
    # A count comparison is only meaningful when both sides ran the same number
    # of tests. The sheet's numbers were taken on the vendor's tree at
    # certification time; a newer checkout collects more (or fewer) cases, and
    # then "your 75 became my 220" is a property of the checkout, not a verdict
    # on the deployment. Saying so is different from calling it a mismatch.
    comparable = collected == official_total
    report["comparable"] = comparable
    problems = []
    if completed.returncode != 0 or counts.get("failed") or counts.get("error"):
        problems.append(issue("official_suite_failed", "the official suite reported failures",
                              expected=0, actual=counts.get("failed", 0) + counts.get("error", 0),
                              path=["suite", "counts"]))
    if comparable:
        report["match"] = all(counts.get(key, 0) == value for key, value in expected.items())
        if not report["match"]:
            problems.append(issue("official_suite_count_mismatch",
                                  "suite counts differ from the official result",
                                  expected=expected, actual=counts, path=["suite", "counts"]))
    else:
        report["match"] = None
        problems.append(issue("official_suite_not_comparable",
                              "checkout collects a different number of tests than the sheet reports; "
                              "the counts cannot be compared test-for-test",
                              expected=official_total, actual=collected, path=["suite", "counts"]))
    report["problems"] = problems
    report["status"] = "failed" if problems else "passed"
    return redact(report)
