"""Normalize a redacted export and correlate attempts. Gateway data never sets a wire verdict."""
from __future__ import annotations

from collections import defaultdict
import hashlib
from pathlib import Path
import re

from .config import ConfigError, find_secret
from .contracts import SCHEMA_VERSION, validate_contract
from .saved_run import SavedRun, read_object, require

TRACE_HEADERS = ("x-trace-id", "x-request-id", "x-msh-trace-id", "x-moongate-request-id")
_FIELDS = ("upstream_request_id", "upstream_completion_id", "provider", "upstream_model", "upstream_request_sha256",
           "input_tokens", "output_tokens", "reasoning_tokens", "upstream_reasoning_effort", "request_body_keys")


def valid_id(value) -> bool:
    return (isinstance(value, str) and value.lower() not in {"null", "none"} and not find_secret(value)
            and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9./_:@+-]{0,255}", value) is not None)


def _validate(data: dict):
    try:
        validate_contract(data, "gateway-evidence.schema.json")
    except ConfigError as exc:
        raise ConfigError("gateway_evidence_invalid", "gateway record does not match the import schema") from exc
    require(not find_secret(data), "unsafe gateway fields")


def import_fusion(run: SavedRun, path: Path, header: str) -> dict:
    """One redacted row per RequestDone event, optionally enriched with request body keys."""
    require(header in TRACE_HEADERS, "unsupported trace header")
    index = run.by_trace(header)
    source_hash = hashlib.sha256(path.read_bytes()).hexdigest()
    raw = read_object(path)
    require(source_hash == hashlib.sha256(path.read_bytes()).hexdigest(), "gateway source changed")
    require(not find_secret(raw) and isinstance(raw.get("records"), list), "expected a redacted Fusion export")
    records = []
    rewritten = set()
    require(isinstance(raw.get("error_rewrites", []), list), "invalid rewrite list")
    for event in raw.get("error_rewrites", []):
        trace = event.get("trace_id") if isinstance(event, dict) else None
        require(isinstance(trace, str) and trace in index and trace not in rewritten
                and event.get("ordinal", index[trace].ordinal) == index[trace].ordinal, "invalid rewrite trace")
        rewritten.add(trace)
    for entry in raw["records"]:
        trace = entry.get("trace_id") if isinstance(entry, dict) else None
        require(isinstance(trace, str) and trace in index, "unmatched Fusion trace")
        receipt = index[trace]
        require(entry.get("ordinal", receipt.ordinal) == receipt.ordinal
                and entry.get("request_sha256", receipt.request_sha256) == receipt.request_sha256,
                "Fusion record contradicts its receipt")
        # Never propagate free text, errors, prompts, keys, headers or the raw log.
        row = {k: entry[k] for k in _FIELDS if entry.get(k) is not None}
        for src, dst in (("service_version", "version"), ("inference_cluster_id", "cluster")):
            if entry.get(src) is not None:
                row[dst] = entry[src]
        row.update(trace_id=trace, request_sha256=receipt.request_sha256, attempt=entry.get("attempt"),
                   client_status=entry.get("client_status"), upstream_status=entry.get("upstream_status"),
                   error_rewritten=trace in rewritten and entry.get("client_status") is not None)
        records.append(row)
    require(rewritten <= {r["trace_id"] for r in records}, "unmatched rewrite")
    data = {"schema_version": SCHEMA_VERSION, "kind": "gateway_evidence", "source": "fusion",
            "endpoint_requests": 0, "trace_header": header, "report_sha256": run.report_sha256,
            "plan_sha256": run.plan["plan_sha256"], "source_sha256": source_hash,
            "records": records, "status": "incomplete"}
    result = correlate(run, data, importing=True)
    data["status"] = result["status"]
    data["records"].sort(key=lambda r: (index[r["trace_id"]].ordinal, r["attempt"]))
    return data


def _attempt(row: dict) -> dict:
    return {k: row[k] for k in ("attempt", "upstream_status", "upstream_completion_id",
                                "upstream_request_id", "upstream_request_sha256",
                                "upstream_model", "cluster", "version") if k in row}


def correlate(run: SavedRun, data: dict, *, importing: bool = False,
              expected_cluster: str | None = None) -> dict:
    _validate(data)
    require(run.report_sha256 == data["report_sha256"] and run.plan["plan_sha256"] == data["plan_sha256"],
            "gateway evidence belongs to a different run")
    index = run.by_trace(data["trace_header"])
    attempts = defaultdict(list)
    request_ids = set()
    for row in data["records"]:
        receipt = index.get(row["trace_id"])
        require(receipt and receipt.request_sha256 == row["request_sha256"], "trace/request mismatch")
        require(type(row["attempt"]) is int, "invalid attempt index")
        if row["attempt"] and expected_cluster:
            require(row.get("cluster") == expected_cluster, "unexpected or missing upstream cluster")
        if key := row.get("upstream_request_id"):
            require(key not in request_ids, "duplicate upstream request ID")
            request_ids.add(key)
        attempts[receipt.ordinal].append(row)
    groups, missing = [], []
    for receipt in run.receipts:
        rows = sorted(attempts.get(receipt.ordinal, []), key=lambda x: x["attempt"])
        if not rows:
            missing.append(receipt.ordinal)
            continue
        numbers = [r["attempt"] for r in rows]
        require(numbers == [0] or numbers == list(range(1, len(rows) + 1)), "duplicate or missing gateway attempt")
        require(all(not x.get("error_rewritten") for x in rows[:-1]), "rewrite must identify the final response")
        if numbers == [0]:
            require(rows[0]["upstream_status"] is None
                    and not any(rows[0].get(field) for field in ("upstream_request_id", "upstream_completion_id",
                                                               "cluster", "upstream_model", "provider", "upstream_request_sha256")),
                    "attempt zero cannot have upstream evidence")
        final = rows[-1]
        require(receipt.status is not None and final["client_status"] == receipt.status
                and all(row["client_status"] is None for row in rows[:-1]), "ambiguous or inconsistent client status")
        for src, dst in (("input_tokens", "prompt_tokens"), ("output_tokens", "completion_tokens")):
            if final.get(src) is not None and receipt.usage.get(dst) is not None:
                require(final[src] == receipt.usage[dst], "gateway usage differs from receipt")
        details = receipt.usage.get("completion_tokens_details")
        if final.get("reasoning_tokens") is not None and isinstance(details, dict) and "reasoning_tokens" in details:
            require(final["reasoning_tokens"] == details["reasoning_tokens"], "gateway reasoning count differs")
        groups.append({"ordinal": receipt.ordinal, "trace_id": final["trace_id"],
                       "attempts": [r["upstream_status"] for r in rows if r["attempt"]],
                       "final": _attempt(final), "prior_attempts": [_attempt(r) for r in rows[:-1]],
                       "client_status": receipt.status, "error_rewritten": bool(final.get("error_rewritten")),
                       "clusters": sorted({r["cluster"] for r in rows if r.get("cluster")})})
    status = "ready" if groups and not missing else "incomplete"
    require(importing or status == data["status"], "gateway evidence completeness flag differs")
    return {"status": status, "source": data["source"], "trace_header": data["trace_header"],
            "matched": len(groups), "missing": missing,
            "upstream_traces": sum(bool(g["attempts"]) for g in groups),
            "upstream_attempts": sum(len(g["attempts"]) for g in groups), "requests": groups}
