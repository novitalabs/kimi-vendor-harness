"""Offline handoff of verified findings. No request bodies, tool arguments or raw model text."""
from __future__ import annotations

import hashlib
from pathlib import Path
import re
import shlex

from .config import ConfigError, canonical_hash, find_secret, safe_path, strict_json
from .contracts import SCHEMA_VERSION, json_text, validate_contract
from .gateway import TRACE_HEADERS, valid_id
from .saved_run import SavedRun, require

_ACTION = {
    "service": "Check service availability, quota and transport before considering a retest.",
    "execution": "Check the runner, timeout and scenario dependencies before replay.",
    "source_conflict": "Review the recorded contract conflict and independent vendor rule before changing behavior.",
    "gateway_local": "Inspect the gateway validation. No upstream attempt was recorded.",
    "gateway_rewrite": "Compare the last upstream response with the gateway error mapping.",
    "inconclusive": "Check truncation, error attribution and scenario coverage before assigning a defect.",
    "behavior": "Reproduce the public contract mismatch. The failure alone cannot identify its root cause.",
    "model_input": "Reproduce the measured control mismatch in the matching frontend revision.",
}
_FINISH = ("stop", "length", "tool_calls", "content_filter", "engine_overloaded", "server_interrupted",
           "repeat", "unknown", "malformed_byte_sequence", "unexpected_state")
_BOOLEAN = ("error_object", "public_turn", "reasoning", "usage", "usage_details", "no_marker_leak",
            "first_call_only", "no_empty_key", "allow_truncation", "stream_shape", "completion_accounting")
_ENUMS = {"tools": ("required", "none", "allowed"), "finish_reason": _FINISH,
          "content_json": ("object", "any"), "http_version": ("HTTP/1.1", "HTTP/2")}
_NUMERIC = ("prompt_tokens", "prompt_tokens_max_extra", "max_completion_tokens", "minimum_prompt_delta",
            "same_prompt_as", "max_calls", "id_min_suffix")


def _checks(rule: dict) -> dict:
    checks = {k: rule[k] for k in _NUMERIC if type(rule.get(k)) is int}
    checks.update({k: rule[k] for k in _BOOLEAN if type(rule.get(k)) is bool})
    checks.update({k: rule[k] for k, values in _ENUMS.items() if rule.get(k) in values})
    if isinstance(rule.get("content_numbers"), list):
        checks["number_count"] = len(rule["content_numbers"])
    if isinstance(rule.get("stream_checks"), dict):
        checks["stream_checks"] = sorted(k for k in rule["stream_checks"] if re.fullmatch("[a-z_]+", k))
    parameter = rule.get("error_parameter")
    if isinstance(parameter, str) and re.fullmatch(r"[a-z][a-z0-9_.]{0,63}", parameter):
        checks["error_parameter"] = parameter
    return checks


def _projection(run, unit, receipt):
    if receipt is None:
        return {}, {}, {}
    data = safe_path(run.directory, unit["evidence"]).read_bytes()
    require(hashlib.sha256(data).hexdigest() == unit["evidence_sha256"], "receipt changed during export")
    raw = strict_json(data.decode(), reject_duplicates=True)
    body, reply, rule = raw["request"], raw["response"] or {}, raw["expect"]
    controls = {**receipt.controls, **{k: body[k] for k in ("max_tokens", "max_completion_tokens", "stream")
                                      if type(body.get(k)) in (int, bool)}}
    request = {"controls": controls, "template_sha256": raw["template_request_sha256"],
               "binding_sha256": raw["binding_sha256"]}
    for key, count in (("messages", "message_count"), ("tools", "tool_count")):
        request[count] = len(body[key]) if isinstance(body.get(key), list) else None
    usage = {k: receipt.usage[k] for k in ("prompt_tokens", "completion_tokens", "total_tokens")
             if type(receipt.usage.get(k)) is int}
    reasoning = (receipt.usage.get("completion_tokens_details") or {})
    if isinstance(reasoning, dict) and type(reasoning.get("reasoning_tokens")) is int:
        usage["reasoning_tokens"] = reasoning["reasoning_tokens"]
    finish = reply.get("finish_reason")
    response = {"http_status": receipt.status, "finish_reason": finish if finish in _FINISH else None,
                "usage": usage, "tool_call_count": len(reply.get("calls") or []),
                "public_content_present": bool(reply.get("content")), "reasoning_present": bool(reply.get("reasoning")),
                "sse_done": bool(reply.get("done")) if unit["mode"] == "stream" else None}
    if reply.get("http_version") in _ENUMS["http_version"]:
        response["http_version"] = reply["http_version"]
    if re.fullmatch("[0-9a-f]{64}", reply.get("raw_bytes_sha256") or ""):
        response["raw_bytes_sha256"] = reply["raw_bytes_sha256"]
    if unit["mode"] == "stream":
        response["chunk_count"] = len(reply.get("chunks", []))
    branches = rule.get("any_of") or [rule]
    expected = {"http_statuses": sorted({v["status"] for v in branches if type(v.get("status")) is int}),
                "oracle_sha256": canonical_hash(rule), "checks": _checks(rule)}
    if "any_of" in rule:
        expected["alternatives"] = [{"status": v["status"], "checks": _checks(v)} for v in branches]
    return request, response, expected


def _record(run, view, finding, route, receipt, measured):
    n = finding["ordinal"]
    unit = run.report["results"][n - 1]
    case = next(c for c in run.plan["cases"] if c["id"] == unit["id"])
    require(re.fullmatch(r"[\w.\-]+", case["id"]) and re.fullmatch(r"[\w.\-]+", view["model"]),
            "unsupported reproduction selector")
    header = (view["gateway"] or {}).get("trace_header")
    if not header and receipt:
        header = next((k for k in TRACE_HEADERS if valid_id(receipt.headers.get(k))), None)
    trace = receipt.headers.get(header) if receipt and header else None
    if not valid_id(trace):
        trace = None
    identity = {"case": case["id"], "ordinal": n, "stage": case["stage"],
                "trace_header": header if trace else None, "trace_id": trace,
                "repeat": unit.get("repeat"), "group": unit.get("group"), "step": unit.get("step"),
                "mode": unit.get("mode"), "receipt_sha256": unit.get("evidence_sha256"),
                "request_sha256": receipt.request_sha256 if receipt else None,
                "producer": run.plan["producer"], "token_parameter": run.plan["execution"]["token_parameter"],
                "plan_sha256": view["plan_sha256"], "report_sha256": view["report_sha256"],
                "related_ordinals": [i for i, r in enumerate(run.report["results"], 1) if r["id"] == case["id"]]}
    expected_source = "eval/" + case["stage"] + "/cases.jsonl"
    if case.get("file") == expected_source and type(case.get("line")) is int:
        identity["locator"] = f"{expected_source}#{case['line']}"
    components = [k for k in case["likely_components"] if re.fullmatch(r"[a-zA-Z0-9_.-]+", k)]
    request, response, expected = _projection(run, unit, receipt)
    expected["requirements"] = [
        {k: row[k] for k in ("id", "document_source", "revision", "mandatory", "coverage") if k in row}
        for row in run.plan["items"] if row["id"] in finding["items"]
    ]
    actual = {"status": unit["status"], "http_status": response.get("http_status"),
              "codes": finding["codes"], "measurement_mismatches": measured, "likely_components": components,
              "items": finding["items"], "category": finding["category"]}
    for problem in unit["problems"]:
        if problem["code"] == "content_numbers_mismatch" and isinstance(problem.get("actual"), list):
            actual["number_count"] = len(problem["actual"])
    command = shlex.join(["kimi-harness", "plan", "--model", view["model"], "--select",
                          case["id"], "--repeat", str(run.plan["repeat"]), "--format", "summary"])
    prefix = "Diagnostic run. " if view["acceptance"]["diagnostic"] else ""
    notes = [f"# {case['id']} · #{n}", "", prefix + _ACTION[finding["category"]], "",
             f"Recorded wire status **{unit['status']}** · {', '.join(finding['codes']) or 'model input'}",
             f"Related requests · {', '.join(map(str, identity['related_ordinals']))}",
             "See [requirements and checks](expected.json), [outcome](actual.json), "
             "[response](response.redacted.json) and [routing](gateway-evidence.json).", "",
             f"Stage `{case['stage']}` · {unit.get('mode')} · Step {unit.get('step')} · Repeat {unit.get('repeat')}",
             f"Contract `{view['contract']['revision']}` · Plan `{view['plan_sha256']}`", "",
             "Preview the whole case with the original producer and fixtures. Preserve prior turns, supplied "
             "controls and mode. Confirm the contract and target separately before any execution.", "",
             "```bash", command, "```", "",
             "Use the receipt digest to locate the original in restricted storage. These projections omit text "
             "and credentials. A new plan alone makes no requests."]
    return {"request-identity.json": identity, "request.redacted.json": request,
            "response.redacted.json": response, "expected.json": expected, "actual.json": actual,
            "gateway-evidence.json": route or None,
            "deployment-identity.json": {"declared": view["declared_target"], "snapshots": view["deployment"]},
            "reproduction.md": "\n".join(notes) + "\n"}


def export_failures(run: SavedRun, view: dict, directory: Path) -> None:
    """Write a private, create-only directory and publish the index last."""
    findings = {f["ordinal"]: f for f in view["e2e"]["findings"]}
    checks = {}
    if view["gate"] != "e2e":
        for check in (view["thinking"] or {}).get("mismatches", []):
            n = check["ordinal"]
            checks.setdefault(n, []).append(check)
            findings.setdefault(n, {"case": check["case"], "ordinal": n, "category": "model_input",
                                    "status": "failed", "items": [], "codes": []})
            if check["item"] not in findings[n]["items"]:
                findings[n] = {**findings[n], "items": [*findings[n]["items"], check["item"]]}
    routes = {r["ordinal"]: r for r in (view["gateway"] or {}).get("requests", [])}
    receipts = {r.ordinal: r for r in run.receipts}
    files = {}
    lines = ["# Developer handoff", "", f"Gate `{view['gate']}` · Result **{view['status']}** · "
             f"Selected HTTP behavior **{view['e2e']['status']}**", "",
             f"Packets {len(findings)} · Unexecuted units {len(view['e2e']['unexecuted'])} · "
             f"Observation-only successes {len(view['e2e']['observations'])}", "",
             "Check the original evidence before assigning cause. A packet covers one finding. "
             "Separate acceptance obligations can remain open even when there are no packets.", "",
             "| Request | Case | Result | Expected → actual HTTP | Upstream attempts | Triage | Codes |",
             "|---:|---|---|---|---|---|---|"]
    for n, finding in sorted(findings.items()):
        packet = _record(run, view, finding, routes.get(n, {}), receipts.get(n), checks.get(n, []))
        http = "/".join(map(str, packet["expected.json"].get("http_statuses", []))) or "—"
        attempts = (" → ".join(map(str, routes[n]["attempts"])) or "none") if n in routes else "unknown"
        lines.append(f"| [#{n}]({n:06d}/reproduction.md) | {finding['case']} | {finding['status']} | "
                     f"{http} → {packet['actual.json']['http_status'] or '—'} | {attempts} | "
                     f"{finding['category']} | {', '.join(finding['codes']) or 'model input'} |")
        for name, obj in packet.items():
            require(not find_secret(obj), "unsafe diagnostic projection")
            text = obj if name.endswith(".md") else json_text(obj)
            files[f"{n:06d}/{name}"] = text.encode("utf-8")
    files["summary.md"] = ("\n".join(lines) + "\n").encode()
    index = {"kind": "failure_bundle", "schema_version": SCHEMA_VERSION, "endpoint_requests": 0,
             "model": view["model"], "contract": view["contract"], "gate": view["gate"],
             "diagnostic": view["acceptance"]["diagnostic"], "report_sha256": view["report_sha256"],
             "plan_sha256": view["plan_sha256"], "review_sha256": canonical_hash(view),
             "ordinals": sorted(findings), "files": {k: hashlib.sha256(v).hexdigest() for k, v in files.items()}}
    require(not find_secret(index), "unsafe diagnostic index")
    validate_contract(index, "failure-bundle.schema.json")
    files["index.json"] = json_text(index).encode()
    try:
        directory.mkdir(parents=True, mode=0o700, exist_ok=False)
    except FileExistsError as exc:
        raise ConfigError("arguments_invalid", "use a new failure directory") from exc
    for name, value in files.items():
        target = directory / name
        target.parent.mkdir(mode=0o700, exist_ok=True)
        with target.open("xb") as f:
            f.write(value)
