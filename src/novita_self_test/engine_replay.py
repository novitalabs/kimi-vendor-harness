"""Offline frontend replay of client JSON. This path cannot produce runtime observations."""
from __future__ import annotations

import hashlib
from pathlib import Path
import re

from .adapter_process import exchange
from .config import ConfigError, canonical_hash, find_secret, safe_path, strict_json
from .contracts import SCHEMA_VERSION, validate_contract
from .execution_plan import load_plan, replay_plan
from .gateway import correlate
from .model_contract import identity
from .saved_run import read_object, read_run, request_controls, require
from .thinking_verification import _matches, thinking_scope


def _from_receipts(directory: Path, gateway: Path | None):
    run = read_run(directory)
    witnesses, _ = thinking_scope(run.plan)
    attempts = {}
    header = "x-trace-id"
    gateway_hash = None
    if gateway:
        data = read_object(gateway)
        correlate(run, data)
        header = data["trace_header"]
        gateway_hash = canonical_hash(data)
        index = run.by_trace(header)
        attempts = {index[r["trace_id"]].ordinal: r for r in data["records"] if r["client_status"] is not None}
    rows = []
    for receipt in run.receipts:
        if receipt.coordinate[0] not in witnesses:
            continue
        saved = run.report["results"][receipt.ordinal - 1]
        path = safe_path(directory, saved["evidence"])
        raw = path.read_bytes()
        require(hashlib.sha256(raw).hexdigest() == saved["evidence_sha256"], "receipt changed during replay")
        request = strict_json(raw.decode(), reject_duplicates=True)["request"]
        require(canonical_hash(request) == receipt.request_sha256, "cannot replay a redacted request")
        row = {"ordinal": receipt.ordinal, "case": saved["id"], "step": saved["step"],
               "request_sha256": receipt.request_sha256, "wire_status": receipt.status,
               "trace_id": receipt.headers.get(header)}
        if upstream := attempts.get(receipt.ordinal):
            row["gateway"] = {k: upstream[k] for k in ("attempt", "upstream_status", "upstream_model", "upstream_completion_id", "upstream_request_id",
                               "upstream_reasoning_effort", "request_body_keys", "error_rewritten") if k in upstream}
        rows.append((row, request))
    return run.plan, rows, run.report_sha256, gateway_hash


def _from_plan(path: Path):
    plan = load_plan(path)
    witnesses, _ = thinking_scope(plan)
    units = replay_plan(plan)
    rows = []
    for ordinal, unit in enumerate(units, 1):
        if unit.case["id"] in witnesses:
            require("continue_from" not in unit.step, "use a run directory for bound continuations")
            rows.append(({"ordinal": ordinal, "case": unit.case["id"], "step": unit.step_index,
                          "request_sha256": canonical_hash(unit.request)}, unit.request))
    return plan, rows, None, None


def _adapter_row(line: str, key: str, revision: str) -> dict:
    try:
        row = strict_json(line, reject_duplicates=True)
        validate_contract(row, "engine-probe.schema.json")
        if row["id"] != key or row["producer"]["revision"] != revision or find_secret(row):
            raise ValueError
        if row["stage"] == "prepared":
            observed = row["observed"]
            controls = row["controls"]
            if (row["channel"] != observed["rendered_channel"]
                    or controls["enabled"] != (row["channel"] == "think")
                    or controls["effort"] != observed["rendered_effort"]
                    or ("keep" in controls) != observed["normalized_keep"]["present"]
                    or controls.get("keep") != observed["normalized_keep"].get("value")):
                raise ValueError
        return row
    except (ValueError, RecursionError, ConfigError) as exc:
        raise ConfigError("engine_replay_invalid", "invalid or unbound frontend probe output") from exc


def replay(*, directory: Path | None, plan_path: Path | None, gateway: Path | None,
           adapter: str, revision: str, timeout: float) -> dict:
    if bool(directory) == bool(plan_path) or (gateway and not directory):
        raise ConfigError("arguments_invalid", "supply one plan or run, with gateway evidence only for a run")
    if not re.fullmatch("[a-f0-9]{40}", revision):
        raise ConfigError("arguments_invalid", "supply the expected full engine Git SHA")
    plan, rows, report_hash, gateway_hash = _from_receipts(directory, gateway) if directory else _from_plan(plan_path)
    if not rows:
        raise ConfigError("engine_replay_invalid", "no thinking witnesses to replay")
    _, checks = thinking_scope(plan)
    payload = [{"id": str(row["ordinal"]), "request": req} for row, req in rows]
    lines, _, problems, status = exchange(adapter, payload, timeout)
    if status != "passed" or problems or len(lines) != len(rows):
        raise ConfigError("engine_replay_invalid", "offline adapter failed or returned an incomplete batch")
    producer = None
    definitions = {case["id"]: case for case in plan["cases"]}
    results = []
    for (row, req), line in zip(rows, lines, strict=True):
        outcome = _adapter_row(line, str(row["ordinal"]), revision)
        if producer is None:
            producer = outcome["producer"]
        require(producer == outcome.pop("producer"), "mixed engine adapters")
        outcome.pop("id")
        row["frontend"] = outcome
        expect = definitions[row["case"]]["steps"][row["step"]]["expect"]
        alternatives = expect.get("any_of") or [expect]
        row["expected_http"] = sorted({branch["status"] for branch in alternatives})
        if outcome["stage"] == "prepared":
            row["admission"] = "prepared" if 200 in row["expected_http"] else "prepared_for_negative"
        elif outcome.get("status") == 400:
            fields = [branch.get("error_parameter") for branch in alternatives if branch["status"] == 400]
            if not fields:
                row["admission"] = "unexpected_rejection"
            elif any(not key or key in (outcome.get("param"), outcome.get("error_field")) for key in fields):
                row["admission"] = "rejected"
            else:
                row["admission"] = "unattributed_rejection"
        else:
            row["admission"] = "unknown"
        row["client"] = request_controls(req)
        row["checks"] = []
        for item, fields in checks.get((row["case"], row["step"]), []):
            observed = outcome.get("observed", {})
            missing = sorted(fields.keys() - observed.keys())
            different = sorted(k for k in fields.keys() & observed.keys() if not _matches(k, observed[k], fields[k]))
            row["checks"].append({"item": item, "missing": missing, "mismatches": different})
        results.append(row)
    mismatches = sum(bool(c["mismatches"]) for r in results for c in r["checks"])
    missing = sum(bool(c["missing"]) for r in results for c in r["checks"])
    prepared = sum(r["frontend"]["stage"] == "prepared" for r in results)
    rejected = sum(r["frontend"].get("status") == 400 for r in results)
    failures = [r["ordinal"] for r in results if r["admission"] == "unexpected_rejection"]
    uncertain = [r["ordinal"] for r in results if r["admission"] in {
        "unknown", "unattributed_rejection", "prepared_for_negative"}]
    return {"schema_version": SCHEMA_VERSION, "kind": "engine_replay", "source": "source_replay",
            "input": "client_body", "endpoint_requests": 0, "producer": producer,
            "plan_sha256": plan["plan_sha256"], "report_sha256": report_hash, "gateway_sha256": gateway_hash,
            "served_model": plan["target"]["served_model"],
            "contract": plan["contract"], "comparison_contract": identity(plan["model"]),
            "status": "failed" if mismatches or failures else "incomplete" if missing or uncertain else "ready",
            "prepared": prepared, "rejected": rejected, "mismatched_checks": mismatches,
            "missing_checks": missing, "records": results,
            "scope": "Client JSON through an offline frontend with test tokenizer and empty sampling hints. "
                     "No gateway replay, model generation or same-request engine evidence."}
