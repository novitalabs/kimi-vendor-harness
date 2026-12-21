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

import re
import subprocess
import tempfile
from collections import Counter
from pathlib import Path
from typing import Any

from .config import ConfigError, ServiceAccess, canonical_hash, find_secret, redact, strict_json
from .model_contract import DEFAULT_MODEL, identity, load_profile
from .kvv_policy import (ENVIRONMENT, child_environment, inputs, observations,
                         parameter_matrix, policy, service_faults)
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
    "toolcall-reject-cases": {
        "target": "tests/toolcall_reject_cases",
        "official": None, "official_result": None,
        "official_note": "Included in run_eval.sh. The sheet assigns no separate score.",
        "title": "Malformed tool call rejection", "args": ["-ra", "-v"],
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
    from .contracts import validate_contract

    try:
        value = strict_json(path.read_text(encoding="utf-8"), reject_duplicates=True)
    except (OSError, ValueError) as exc:
        raise ConfigError("official_suite_report_invalid",
                          f"cannot read suite report: {path}") from exc
    if not isinstance(value, dict) or value.get("kind") != "official_suite":
        raise ConfigError("official_suite_report_invalid",
                          "a suite report must have kind 'official_suite'",
                          expected="official_suite", actual=value.get("kind") if isinstance(value, dict) else None, path=["suite_report"])
    validate_contract(value, "official-suite.schema.json")
    return value


def suite_rows(model: str = DEFAULT_MODEL, baseline: str = "regression") -> list[dict[str, Any]]:
    """The catalog row, field by field.

    Spreading the definition would leak whatever a future key happens to be and
    fail the catalog contract at the caller; naming the fields keeps the
    contract and the output in step.
    """
    profile = load_profile(model)
    enabled = profile["contract"]["suites"]
    if not enabled:
        return []
    pin = policy(profile, baseline)
    return [{"suite": name, "baseline": baseline, "state": pin["state"], "commit": pin["commit"],
             "collection": pin["collections"][name],
             **({"parameter_matrix": parameter_matrix()} if name == "params" else {}),
             **({"thinking": pin["collections"]["thinking"]} if name == "k3-features" else {}),
             **{key: definition[key] for key in CATALOG_FIELDS if key in definition}}
            for name, definition in OFFICIAL_SUITES.items() if name in enabled]


def load_suite(name: str, focus: str | None = None, k3_workers: int = 1) -> dict[str, Any]:
    if name not in OFFICIAL_SUITES:
        raise ConfigError("official_suite_unknown",
                          f"unknown official suite: {name}",
                          expected=sorted(OFFICIAL_SUITES), actual=name, path=["suite"])
    definition = {"suite": name, **OFFICIAL_SUITES[name]}
    if k3_workers != 1:
        if name != "k3-features" or focus or k3_workers != 5:
            raise ConfigError("arguments_invalid", "five workers require the complete K3 feature suite")
        definition["args"] = ["-n", "5", *definition["args"]]
    if focus is not None:
        if name != "k3-features" or focus != "thinking":
            raise ConfigError("official_suite_unknown", "thinking focus requires k3-features")
        definition.update(target="tests/k3_features/test_thinking_effort.py",
                          official=None, official_result=None, title="K3 Thinking Effort (upstream subset)")
    return definition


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
    if find_secret(extra or []) or any(arg.split("=", 1)[0] in {"--api-key", "--api_key", "--authorization"}
                                       for arg in extra or []):
        raise ConfigError("credential_material_forbidden", "suite credentials must stay out of command arguments")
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
    if not (target.is_file() if target.suffix == ".py" else target.is_dir()):
        raise ConfigError("official_suite_checkout_invalid",
                          f"checkout does not contain {definition['target']}",
                          expected=str(target), actual=str(root), path=["checkout"])
    return root


def _git(args: list[str], *, cwd: Path):
    return subprocess.run(["git", "--no-optional-locks", *args], cwd=cwd, capture_output=True, timeout=10, check=False)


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


def checkout_clean(root: Path) -> bool | None:
    """Only a checkout root without tracked, staged or untracked changes is clean."""
    try:
        prefix = _git(["rev-parse", "--show-prefix"], cwd=root)
        if prefix.returncode or prefix.stdout.strip():
            return None
        status = _git(["status", "--porcelain=v1", "--untracked-files=normal",
                       "--ignore-submodules=none"], cwd=root)
        return not status.stdout if status.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        return None


def suite_provenance(report: dict, service: ServiceAccess, pin: dict, clean: bool | None) -> dict:
    """Bind every input capable of changing test selection or the outbound JSON."""
    definition = load_suite(report["suite"], report.get("focus"), report.get("k3_workers", 1))
    expected = build_command(Path(report["checkout"]), definition, service)[1:]
    actual = report["command"][1:]
    suffix = actual[len(expected):]
    display = {"-v", "-vv", "--verbose", "--color=yes", "--color=no", "--color=auto",
               "--tb=long", "--tb=short", "--tb=auto", "--tb=line", "--tb=no", "--tb=native"}
    target = (not service.headers and report.get("service_sha256") == canonical_hash(service.public_dict())
              and actual[:len(expected)] == expected and report["target"] == definition["target"])
    arguments = target and all(a in display for a in suffix) and report["mode"] == "official"
    revision = report.get("revision") == pin["commit"]
    spec = pin["collections"][report.get("focus") or report["suite"]]
    collected = report.get("breakdown")
    collection = bool(collected and collected.get("node_sha256") == spec["sha256"]
                      and collected["collected"] == spec["nodes"] and collected["offline"] == spec["offline"])
    dataset = (clean is True and revision and not report["unfetched_lfs"]
               and report["inputs"] == {k: pin[k] for k in ("dataset_sha256", "lock_sha256")})
    invocation = {"suite": report["suite"], "target": definition["target"], "commit": pin["commit"],
                  "args": definition["args"], "think_mode": service.think_mode, "mode": report["mode"],
                  "environment": ENVIRONMENT, "inputs": report["inputs"], "collection": spec,
                  "parameter_matrix": parameter_matrix() if report["suite"] == "params" else None,
                  "baseline": pin["name"], "state": pin["state"], "python": report["command"][0],
                  "versions": (report.get("http") or {}).get("versions", {})}
    return {"expected_revision": pin["commit"], "revision_verified": revision, "working_tree_clean": clean,
            "arguments_verified": arguments, "target_verified": target, "dataset_verified": dataset,
            "collection_verified": collection,
            "verified": arguments and dataset and collection and service.think_mode == "kimi",
            "invocation_sha256": canonical_hash(invocation)}


def verify_suite_binding(report: dict, service: ServiceAccess, profile: dict, root: Path) -> None:
    """Recompute the saved lineage without requiring the checkout during relay."""
    proof = report.get("provenance")
    if not proof:
        return  # Legacy counts are visible but cannot establish a pass.
    if (not all(key in report for key in ("baseline", "baseline_state", "environment", "collection", "inputs"))
            or not report.get("command")):
        raise ConfigError("official_suite_report_invalid", "suite provenance is incomplete")
    pin = policy(profile, report["baseline"], root)
    definition = load_suite(report["suite"], report.get("focus"), report.get("k3_workers", 1))
    expected = suite_provenance(report, service, pin, proof["working_tree_clean"])
    if report.get("counts") is not None:
        http = report.get("http") or {}
        statuses = http.get("statuses", {})
        if (not report.get("executed") or report.get("exit_code") is None or not http
                or http["service_faults"] != service_faults(statuses)
                or http["observed"] and (not sum(statuses.values()) or not http["versions"])
                or _parameter_status_mismatch(report, http)):
            raise ConfigError("official_suite_report_invalid", "suite HTTP evidence is inconsistent")
        check = report.copy()
        _assess(check, report["counts"])
        if any(check[k] != report.get(k) for k in ("collected", "match", "comparable", "baseline_match",
                                                      "pytest_status", "status", "problems")):
            raise ConfigError("official_suite_report_invalid", "suite tally contradicts its saved result")
    if (proof != expected or report["official"] != definition["official"]
            or report.get("parameter_matrix") != (parameter_matrix() if report["suite"] == "params" else None)
            or report["baseline_state"] != pin["state"] or report["environment"] != ENVIRONMENT
            or report["collection"] != pin["collections"][report.get("focus") or report["suite"]]
            or (report["status"] == "passed" and not (expected["verified"] and verified_result(report)))):
        raise ConfigError("official_suite_report_invalid", "suite provenance differs from its target or pinned command")


def _parameter_status_mismatch(report: dict, http: dict) -> bool:
    """Each Params response has one recorded label, including repeated probes."""
    if report["suite"] != "params":
        return bool(http.get("parameters"))
    counts = Counter(str(code) for _, code in http.get("parameters", []))
    return counts != {k: v for k, v in http["statuses"].items() if k != "transport"}


def verified_result(report: dict) -> bool:
    counts = report.get("counts") or {}
    spec = report["collection"]
    http = report.get("http") or {}
    return (report["executed"] and report["exit_code"] == 0 and report["baseline_match"] is True
            and (report["suite"] != "params" or http.get("parameters") == parameter_matrix())
            and counts.get("passed") == spec["nodes"] - spec["skipped"]
            and counts.get("skipped", 0) == spec["skipped"] and sum(counts.values()) == spec["nodes"]
            and report["collected"] == spec["nodes"] and http.get("observed") and not http.get("service_faults"))


def collect_breakdown(root: Path, definition: dict, command: list[str], environment: dict) -> dict | None:
    # Collect the approved population before selecting an endpoint-only diagnostic.
    quiet = ["-q"] * (1 + definition["args"].count("-v"))
    argv = [*command, *quiet, "--collect-only", "-p", "no:cacheprovider"]
    try:
        completed = subprocess.run(argv, cwd=root, capture_output=True, timeout=120, check=False, env=environment)
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode:
        return None
    lines = completed.stdout.decode("utf-8", errors="replace").splitlines()
    nodes = [line.strip() for line in lines if line.startswith("tests/") and "::" in line]
    if not nodes or len(nodes) != len(set(nodes)):
        return None
    declared = definition.get("offline") or []
    offline = sum(any(name in node for name in declared) for node in nodes)
    return {"collected": len(nodes), "offline": offline, "endpoint": len(nodes) - offline,
            "node_sha256": canonical_hash(sorted(nodes))}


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


def _tally(report: dict, completed: subprocess.CompletedProcess) -> None:
    """Keep native pytest, sheet comparison and HTTP health independent."""
    output = (completed.stdout + completed.stderr)[-MAX_OUTPUT_BYTES:].decode("utf-8", errors="replace")
    report["exit_code"] = completed.returncode
    try:
        counts = parse_counts(output)
    except ConfigError:
        report.update(status="failed", problems=[issue("official_suite_output_unparsable",
                      "no pytest summary was available", path=["suite", "output"])])
        return
    _assess(report, counts)


def _assess(report: dict, counts: dict[str, int]) -> None:
    total = sum(counts.values())
    spec = report["collection"]
    expected = report["official"]
    comparable = bool(expected and total == sum(expected.values()))
    match = all(counts.get(k, 0) == v for k, v in expected.items()) if comparable else None
    native_failed = bool(report["exit_code"] or counts.get("failed") or counts.get("error"))
    baseline_match = (not native_failed and total == spec["nodes"]
                      and counts.get("passed") == total - spec["skipped"]
                      and counts.get("skipped", 0) == spec["skipped"])
    report.update(counts=counts, collected=total, comparable=comparable, match=match,
                  baseline_match=baseline_match, pytest_status="failed" if native_failed else "passed")
    problems = []
    if native_failed:
        problems.append(issue("official_suite_failed", "the official suite reported failures",
                              expected=0, actual=counts.get("failed", 0) + counts.get("error", 0),
                              path=["suite", "counts"]))
    if match is False:
        problems.append(issue("official_suite_count_mismatch", "suite counts differ from the official result",
                              expected=expected, actual=counts, path=["suite", "counts"]))
    if expected and not comparable:
        problems.append(issue("official_suite_not_comparable", "the source and sheet totals differ",
                              expected=sum(expected.values()), actual=total, path=["suite", "counts"]))
    if not report["http"]["observed"] or report["http"]["service_faults"]:
        problems.append(issue("official_suite_http_unconfirmed",
                              "transport evidence is missing or contains service failures",
                              actual=report["http"]["statuses"], path=["suite", "http"]))
    if report["suite"] == "params" and report["http"].get("parameters") != parameter_matrix():
        problems.append(issue("official_suite_params_incomplete", "the observed HTTP matrix differs from the 31 Kimi probes",
                              path=["suite", "http", "parameters"]))
    if not report["provenance"]["verified"]:
        problems.append(issue("official_suite_identity_unverified", "unverified dataset, dialect or invocation",
                              path=["suite", "provenance"]))
    if not baseline_match and not native_failed and report["mode"] == "official":
        problems.append(issue("official_suite_baseline_mismatch", "tally differs from the pinned population",
                              expected=spec, actual=counts, path=["suite", "counts"]))
    report["problems"] = problems
    report["status"] = ("failed" if native_failed or match is False else
                        "passed" if report["provenance"]["verified"] and verified_result(report) else "incomplete")


def run_suite(name: str, *, checkout: Path, service: ServiceAccess, execute: bool = False,
              python: str = "python", extra: list[str] | None = None,
              timeout: float = DEFAULT_TIMEOUT, endpoint_only: bool = False,
              baseline: str = "regression", focus: str | None = None, collect_only: bool = False,
              k3_workers: int = 1) -> dict:
    """Preview, collect offline, or explicitly run one vendor-owned selection."""
    definition = load_suite(name, focus, k3_workers)
    profile = load_profile(service.model_family)
    if name not in profile["contract"]["suites"]:
        raise ConfigError("official_suite_unknown", f"{name} is not bound to {service.model_family}")
    if (focus and endpoint_only) or (collect_only and (execute or endpoint_only or extra)):
        raise ConfigError("arguments_invalid", "collection and focused views must use their declared scope")
    check_mode(resolve_protocol(profile["authority"]["stream_protocol"]), service.think_mode)
    root = check_checkout(checkout, definition)
    pin = policy(profile, baseline)
    clean = checkout_clean(root)
    run_extra = [*(extra or []), *(deselect_args(definition) if endpoint_only else [])]
    command = build_command(root, definition, service, python=python, extra=run_extra)
    report = {
        "schema_version": SCHEMA_VERSION, "kind": "official_suite", "suite": name, "title": definition["title"],
        "contract": identity(service.model_family), "service_sha256": canonical_hash(service.public_dict()),
        "target": definition["target"], "checkout": str(root), "command": command,
        "revision": checkout_revision(root), "baseline": baseline, "baseline_state": pin["state"],
        "focus": focus, "collection": pin["collections"][focus or name],
        **({"k3_workers": k3_workers} if name == "k3-features" else {}),
        **({"parameter_matrix": parameter_matrix()} if name == "params" else {}),
        "inputs": inputs(root), "environment": ENVIRONMENT, "http": None, "pytest_status": None,
        "official": definition["official"], "official_result": definition["official_result"],
        "official_note": definition.get("official_note"), "baseline_match": None,
        "executed": False, "counts": None, "exit_code": None, "match": None,
        "collected": None, "comparable": None,
        "mode": "endpoint_only" if endpoint_only else "official", "breakdown": None,
        "endpoint_requests": None, "unfetched_lfs": unfetched_lfs(root),
        "note": "Status describes the pinned run. match compares sheet counts only. "
                "HTTP observations are diagnostic. Neither candidate nor regression confers certification.",
    }

    def stop(code: str, message: str, status: str = "blocked") -> dict:
        report.update(status=status, problems=[issue(code, message, path=["suite"])])
        return redact(report)

    report["provenance"] = suite_provenance(report, service, pin, clean)
    if report["unfetched_lfs"]:
        report.update(status="failed", problems=[issue("official_suite_lfs_unfetched",
                      "materialize Git LFS content before running the suite",
                      actual=report["unfetched_lfs"][:20], path=["checkout"])])
        return redact(report)
    if not execute and not collect_only:
        report.update(status="blocked", problems=[issue("official_suite_authorization_required",
                      "pass --execute to run the official suite", expected=True, actual=False, path=["suite"])])
        return redact(report)
    if not report["provenance"]["dataset_verified"] or service.headers:
        return stop("official_suite_identity_unverified", "check the clean revision, data, lock and target headers")
    with tempfile.TemporaryDirectory(prefix="kvh-pytest-") as directory:
        scratch = Path(directory)
        environment = child_environment(root, scratch)
        if service.api_key_env not in ENVIRONMENT:
            environment.pop(service.api_key_env, None)
        base = build_command(root, definition, service, python=python)
        report["breakdown"] = collect_breakdown(root, definition, base, environment)
        report["provenance"] = suite_provenance(report, service, pin, clean)
        if not report["provenance"]["collection_verified"]:
            return stop("official_suite_identity_unverified", "pytest node IDs differ from the pinned collection")
        if collect_only:
            report.update(status="ready", problems=[])
            return redact(report)
        secret = service.credential()
        if not secret:
            return stop("official_suite_identity_unverified", "the bound credential variable is unavailable")
        environment["KIMI_API_KEY"] = secret
        if name == "params":
            environment["KVH_PARAMS"] = "1"
        report["executed"] = True
        try:
            completed = subprocess.run(command, cwd=root, env=environment, capture_output=True,
                                       timeout=timeout, check=False)
        except subprocess.TimeoutExpired:
            report.update(status="failed", problems=[issue("official_suite_timeout", "suite exceeded its time limit",
                          expected=timeout, actual=None, path=["suite", "timeout"])])
            return redact(report, secret)
        report["http"] = observations(scratch)
    clean = checkout_revision(root) == report["revision"] and checkout_clean(root) is True and inputs(root) == report["inputs"]
    report["provenance"] = suite_provenance(report, service, pin, clean)
    _tally(report, completed)
    return redact(report, secret)
