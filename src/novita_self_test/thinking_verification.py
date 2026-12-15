"""Offline, per-request verification of the K3.1 thinking requirements.

The endpoint report remains independent. A second verdict can use measured
model-input fields only for the same saved request, trace and plan.
"""
from __future__ import annotations

import hashlib
import math
import re
from collections import defaultdict
from pathlib import Path

from .capability_runtime import Reply, _outcome, assert_reply, parse_reply
from .case_catalog import load_cases
from .config import ConfigError, canonical_hash, find_secret, safe_path, strict_json
from .contracts import SCHEMA_VERSION, validate_contract
from .execution_plan import load_plan, replay_plan
from .item_rollup import item_verdict
from .model_contract import load_profile
from .report_comparison import load_report
from .requirements import load_documents, validate_documents

SAMPLER_FLOATS = {"temperature", "top_p", "presence_penalty", "frequency_penalty"}
SUCCESS = {"passed", "observed"}


def _require(condition, message):
    if not condition:
        raise ConfigError("thinking_evidence_invalid", message)


def _read_capture(path: Path | None, plan: dict) -> tuple[dict, dict]:
    if path is None:
        return {}, {}
    try:
        raw = path.read_bytes()
        capture = strict_json(raw.decode("utf-8"), reject_duplicates=True)
        validate_contract(capture, "thinking-observations.schema.json")
    except (OSError, ConfigError, ValueError, RecursionError) as exc:
        raise ConfigError("thinking_evidence_invalid", "cannot read a valid thinking observation file") from exc
    _require(not find_secret(capture), "observation file contains credential-like material")
    _require(capture["plan_sha256"] == plan["plan_sha256"], "observations belong to a different plan")
    runtime = plan["target"].get("runtime_id")
    _require(not runtime or runtime == capture["runtime_id"], "observed runtime differs from the target")
    by_trace = {}
    for row in capture["observations"]:
        _require(row["trace_id"].lower() not in {"none", "null"}, "placeholder observation trace")
        _require(row["trace_id"] not in by_trace, "duplicate observation trace")
        by_trace[row["trace_id"]] = row
    capture["sha256"] = hashlib.sha256(raw).hexdigest()
    return capture, by_trace


def _read_unit(directory, unit, result, history):
    """Recheck a recorded success from raw HTTP, never take a saved verdict on trust."""
    name = f"{unit.case['id']}-{unit.repeat}-{unit.group}-{unit.mode}-{unit.step_index}.json"
    _require(result.get("evidence") == name, "unexpected unit evidence path")
    try:
        data = safe_path(directory, name).read_bytes()
    except (OSError, ConfigError) as exc:
        raise ConfigError("thinking_evidence_invalid", "cannot open recorded unit evidence") from exc
    _require(hashlib.sha256(data).hexdigest() == result.get("evidence_sha256"), "unit evidence digest mismatch")
    try:
        value = strict_json(data.decode("utf-8"), reject_duplicates=True)
        validate_contract(value, "evidence.schema.json")
    except (OSError, ConfigError, ValueError, RecursionError) as exc:
        raise ConfigError("thinking_evidence_invalid", "cannot read valid unit evidence") from exc
    request_hash = canonical_hash(unit.request)
    saved_result = {k: v for k, v in result.items() if k != "evidence_sha256"}
    _require("continue_from" not in unit.step and value["request_sent"]
             and canonical_hash(value["result"]) == canonical_hash(saved_result)
             and value["binding_sha256"] == canonical_hash(None)
             and canonical_hash(value["expect"]) == canonical_hash(unit.expect)
             and value["template_request_sha256"] == value["request_sha256"]
             == canonical_hash(value["request"]) == request_hash,
             "saved request, expectation or result differs from the frozen unit")
    response = value["response"]
    _require(isinstance(response, dict), "missing recorded response")
    _require(isinstance(response.get("raw"), str) and "status" in response, "missing HTTP response body or status")
    if result["status"] in SUCCESS:
        _require(not response.get("errors") and not response.get("incomplete") and not response.get("invalid_utf8")
                 and hashlib.sha256(response["raw"].encode("utf-8")).hexdigest() == response.get("raw_bytes_sha256"),
                 "cannot replay the recorded HTTP response")
    reply = parse_reply(response["status"], response["raw"], stream=unit.mode == "stream",
                        headers=response.get("headers"), n=unit.request.get("n", 1))
    reply.http_version = response.get("http_version")
    if result["status"] in SUCCESS:
        problems = assert_reply(reply, unit.expect, history, request=unit.request)
        actual = _outcome(reply, unit.expect, problems)[0]
        expected = "observed" if unit.case["role"] == "observation" else "passed"
        _require(actual == "passed" and expected == result["status"] and not result["problems"],
                 "recorded success is not supported by its raw response")
    return reply


def _receipts(directory, units, report, witnesses, header, captures):
    """Index verified steps, rejecting ambiguous joins even on identical request bodies."""
    results = defaultdict(list)
    receipts = defaultdict(list)
    history = defaultdict(list)
    traces = set()
    _require(len(units) == len(report["results"]), "incomplete or duplicated result list")
    attempted = sum(r["status"] not in {"not_run", "unsupported", "contract_unknown"}
                    and r.get("failure_class") != "scenario_dependency_invalid" for r in report["results"])
    _require(report["actual_requests"] == attempted, "request count differs from the recorded units")
    for unit, result in zip(units, report["results"], strict=True):
        key = (unit.case["id"], unit.repeat, unit.group, unit.mode, unit.step_index)
        _require(key == tuple(result.get(k) for k in ("id", "repeat", "group", "mode", "step")),
                 "result order or identity differs from the plan")
        if unit.case["id"] not in witnesses:
            continue
        results[unit.case["id"]].append(result)
        prior = history[key[:3]]
        if result["status"] not in SUCCESS | {"failed", "inconclusive"}:
            # An observation must never turn a failed or unexecuted wire unit green.
            prior.append(Reply(None))
            continue
        reply = _read_unit(directory, unit, result, prior)
        prior.append(reply)
        trace = reply.headers.get(header)
        if isinstance(trace, str) and trace.lower() in {"none", "null"}:
            trace = None
        if trace:
            _require(isinstance(trace, str) and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._:-]{0,255}", trace)
                     and not find_secret(trace) and trace not in traces, "invalid or reused response trace")
            traces.add(trace)
        actual = captures.get(trace, {})
        request_hash = canonical_hash(unit.request)
        if actual:
            _require(actual["request_sha256"] == request_hash, "trace matched a different request body")
        unit_info = {"case": key[0], "repeat": key[1], "group": key[2], "mode": key[3], "step": key[4],
                     "trace_id": trace or None, "request_sha256": request_hash}
        if result["status"] in SUCCESS:
            receipts[(key[0], key[4])].append((unit_info, actual))
    _require(captures.keys() <= traces, "observation trace does not match this run")
    return results, receipts


def thinking_scope(plan: dict) -> tuple[set[str], dict]:
    """Select archived witnesses, keeping the current comparison rules explicitly separate."""
    model = plan["model"]
    profile = load_profile(model)
    scope = profile["contract"].get("thinking_items")
    if not scope or plan.get("contract", {}).get("protocol") != "kimi-stream-k31":
        raise ConfigError("contract_unknown", "engine diagnostics require a Kimi thinking contract")
    cases = {w for row in plan["items"] if row["id"] in scope for w in row["witnesses"]}
    checks = defaultdict(list)
    for document in load_documents(model):
        for item in document["items"]:
            if item["id"] in scope:
                for check in item.get("model_checks", []):
                    checks[(check["case"], check.get("step", 0))].append((item["id"], check["expect"]))
    return cases, checks


def _matches(field, actual, expected):
    if field in SAMPLER_FLOATS:
        # Frontends commonly serialize these settings from float32.
        if type(actual) is int:
            return actual == expected
        return type(actual) is float and math.isclose(actual, expected, rel_tol=0, abs_tol=1e-6)
    return type(actual) is type(expected) and actual == expected


def _check(identity, record, expected):
    actual = {k: record[k] for k in expected if k in record}
    missing = sorted(expected.keys() - actual.keys())
    mismatches = sorted(k for k, v in actual.items() if not _matches(k, v, expected[k]))
    return {**identity, "expected": expected, "actual": actual, "missing": missing, "mismatches": mismatches,
            "status": "failed" if mismatches else "incomplete" if missing else "passed"}


def _item(item, selected, results, receipts):
    wire = item_verdict(item, results, selected)
    checks = []
    checked = set()
    for rule in item.get("model_checks", []):
        unit_key = (rule["case"], rule.get("step", 0))
        for identity, record in receipts[unit_key]:
            checks.append(_check(identity, record, rule["expect"]))
            checked.add(unit_key)
    observed = {(c, r["step"]) for c in item["witnesses"] for r in results[c] if r["status"] == "observed"}
    complete = (bool(checks) and not wire["missing_witnesses"] and observed <= checked
                and len(checked) == len(item["model_checks"])
                and all(c["status"] == "passed" for c in checks))
    status = "incomplete"
    if wire["verdict"] == "failed" or any(c["status"] == "failed" for c in checks):
        status = "failed"
    elif wire["verdict"] == "passed" or (wire["verdict"] == "partial" and complete):
        status = "passed"
    return {"id": item["id"], "mandatory": item["mandatory"], "status": status,
            "wire_verdict": wire["verdict"], "missing_witnesses": wire["missing_witnesses"],
            "codes": wire["codes"], "checks": checks}


def _summary(items):
    statuses = {row["status"] for row in items}
    return "failed" if "failed" in statuses else "passed" if statuses == {"passed"} else "incomplete"


def verify_thinking(directory: Path, observations: Path | None = None, *,
                    engine: Path | None = None, gateway: Path | None = None) -> dict:
    directory = directory.resolve()
    plan = load_plan(safe_path(directory, "plan.json"))
    report = load_report(safe_path(directory, "report.json"))
    units = replay_plan(plan)
    scope = load_profile(plan["model"])["contract"].get("thinking_items", [])
    _require(scope and plan["target"]["think_mode"] == "kimi" and plan["contract"] == report.get("contract")
             and all(plan[k] == report[k] for k in ("plan_sha256", "model", "target", "repeat"))
             and report["planned_requests"] == plan["request_budget"],
             "expected a matching Kimi platform plan and run")
    docs = load_documents(plan["model"])
    _require(not validate_documents(docs, load_cases(model=plan["model"])), "invalid registry bindings")
    rows = {i["id"]: i for d in docs for i in d["items"]}
    _require(set(scope) <= rows.keys(), "thinking requirement is missing from the registry")
    witnesses = {c for name in scope for c in rows[name]["witnesses"]}
    if bool(engine) != bool(gateway) or (engine and observations):
        raise ConfigError("arguments_invalid", "engine evidence requires the matching gateway file and no other capture")
    if engine:
        from .engine_evidence import measurements, read_engine
        from .saved_run import read_run
        saved = read_run(directory)
        _require(saved.plan == plan and saved.report == report, "run changed while binding engine evidence")
        capture, by_trace = measurements(read_engine(saved, gateway, engine))
    else:
        capture, by_trace = _read_capture(observations, plan)
    header = capture.get("trace_header", "x-trace-id")
    results, receipts = _receipts(directory, units, report, witnesses, header, by_trace)
    items = _rollup(plan, rows, scope, results, receipts)
    return {"schema_version": SCHEMA_VERSION, "kind": "thinking_verification", "model": plan["model"], "endpoint_requests": 0,
            "plan_sha256": plan["plan_sha256"], "observations_sha256": capture.get("sha256"), "contract": plan["contract"],
            **({"engine_evidence_sha256": capture["sha256"]} if engine else {}),
            "source": capture.get("source"), "runtime_id": capture.get("runtime_id"), "trace_header": header,
            "status": _summary(items), "mandatory_status": _summary(i for i in items if i["mandatory"]),
            "items": items, "scope": "Selected thinking requirements only. Observation provenance is caller-supplied. "
                                     "This does not certify an endpoint or replace vendor acceptance."}


def _rollup(plan, rows, scope, results, receipts):
    selected = {case["id"] for case in plan["cases"]}
    return [_item(rows[name], selected, results, receipts) for name in scope]


def check_reference(run, data: dict) -> None:
    """Check internal consistency of a standalone claim. Never turn it into an observation."""
    from .saved_run import require

    claims = defaultdict(dict)
    for row in data["items"]:
        for check in row["checks"]:
            trace = check["trace_id"]
            for name, value in check["actual"].items():
                require(trace and (name not in claims[trace] or _matches(name, value, claims[trace][name])),
                        "inconsistent standalone measurements")
                claims[trace][name] = value
    model = run.plan["model"]
    scope = load_profile(model)["contract"].get("thinking_items", [])
    rows = {i["id"]: i for d in load_documents(model) for i in d["items"]}
    results, receipts = defaultdict(list), defaultdict(list)
    for result in run.report["results"]:
        results[result["id"]].append(result)
    header = data["trace_header"]
    traces = {r.ordinal: trace for trace, r in run.by_trace(header).items()}
    for r in run.receipts:
        if run.report["results"][r.ordinal - 1]["status"] in SUCCESS:
            case, repeat, group, step, mode = r.coordinate
            trace = traces.get(r.ordinal)
            identity = {"case": case, "repeat": repeat, "group": group, "step": step, "mode": mode,
                        "trace_id": trace, "request_sha256": r.request_sha256}
            receipts[case, step].append((identity, claims.get(trace, {})))
    items = _rollup(run.plan, rows, scope, results, receipts)
    require(canonical_hash(items) == canonical_hash(data["items"]) and data["status"] == _summary(items)
            and data["mandatory_status"] == _summary(i for i in items if i["mandatory"]),
            "standalone report is inconsistent with its claims")
