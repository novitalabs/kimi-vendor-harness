"""Bind final Fusion attempts to independent, redacted measurements of model input."""
from __future__ import annotations

from collections import Counter
from pathlib import Path

from .config import canonical_hash, find_secret
from .contracts import SCHEMA_VERSION, validate_contract
from .thinking_verification import thinking_scope
from .gateway import correlate
from .model_contract import identity
from .saved_run import SavedRun, read_object, require

_KEYS = ("upstream_request_id", "upstream_completion_id")
_FORWARD = ("attempt", "cluster", "upstream_model", "upstream_request_sha256",
            "upstream_reasoning_effort", "request_body_keys", *_KEYS)


def _join(run: SavedRun, gateway: dict, capture: dict | None, cluster: str | None) -> dict:
    correlate(run, gateway, expected_cluster=cluster)
    header = gateway["trace_header"]
    trace_by_ordinal = {r.ordinal: trace for trace, r in run.by_trace(header).items()}
    target = run.plan["target"]
    runtime = target.get("runtime_id", "")
    witnesses, rules = thinking_scope(run.plan)
    pinned = False
    if capture is not None:
        require(not find_secret(capture), "unsafe engine capture")
        require(capture["plan_sha256"] == run.plan["plan_sha256"] and capture["report_sha256"] == run.report_sha256,
                "engine capture belongs to a different run")
        require(runtime and runtime == capture["runtime_id"], "engine capture runtime does not match deployment")
        commits = {r["commit"] for r in target.get("source_targets", []) if r.get("commit")
                   and r["repo"].rstrip("/").removesuffix(".git").rsplit("/", 1)[-1] == "vllm-int"}
        require(not commits or commits == {capture["revision"]}, "engine source differs from the pinned target")
        pinned = bool(commits)
    # Count IDs across all attempts, including retries. A second occurrence is ambiguous.
    counts = Counter((k, row[k]) for row in gateway["records"] for k in _KEYS if k in row)
    final = {r["trace_id"]: r for r in gateway["records"] if r["client_status"] is not None}
    records, by_id = [], {}
    # A missing correlation key cannot remove an obligation from the denominator.
    for receipt in run.receipts:
        trace = trace_by_ordinal.get(receipt.ordinal)
        case, _, _, step, _ = receipt.coordinate
        wire = run.report["results"][receipt.ordinal - 1]
        if (case not in witnesses or receipt.status != 200 or wire["status"] not in {"passed", "observed"}):
            continue
        required = sorted({field for _, fields in rules.get((case, step), []) for field in fields})
        if not required:
            continue
        attempt = final.get(trace)
        entry = {"ordinal": receipt.ordinal, "trace_id": trace, "case": case,
                 "client": receipt.controls, "wire_verdict": wire["status"],
                 "receipt_sha256": wire["evidence_sha256"], "client_status": receipt.status,
                 "request_sha256": receipt.request_sha256, "required_fields": required,
                 "gateway": None, "capture_index": None, "missing": required}
        records.append(entry)
        if not attempt:
            entry["missing_reason"] = "gateway_event_missing" if trace else "trace_id_missing"
            continue
        if not attempt["attempt"] or attempt["upstream_status"] != 200:
            entry["missing_reason"] = "no_successful_upstream"
            continue
        entry["gateway"] = {k: attempt[k] for k in _FORWARD if k in attempt}
        keys = [(k, attempt[k]) for k in _KEYS
                if k in attempt and attempt[k].lower() not in {"none", "null"}]
        entry["missing_reason"] = "ambiguous_attempt" if keys else "upstream_id_missing"
        for key in keys:
            if counts[key] == 1:
                by_id[key] = entry
                entry["missing_reason"] = "engine_capture_missing" if attempt.get("upstream_model") else "upstream_model_missing"

    seen = set()
    for i, event in enumerate(capture["records"] if capture else []):
        keys = [(k, event[k]) for k in _KEYS if k in event]
        require(all(value.lower() not in {"none", "null"} for _, value in keys), "invalid upstream identifier")
        link = by_id.get(keys[0])
        require(link and all(by_id.get(k) is link for k in keys), "not a unique final successful engine attempt")
        require(link["capture_index"] is None and event["engine_request_id"] not in seen
                and event["engine_request_id"].lower() not in {"none", "null"},
                "invalid or duplicate engine measurement")
        seen.add(event["engine_request_id"])
        upstream = link["gateway"]
        require(type(event["attempt"]) is int and event["attempt"] == upstream["attempt"]
                and event["model"] == upstream.get("upstream_model")
                and all(event.get(k, link[k]) == link[k] for k in ("trace_id", "request_sha256")),
                "engine identity differs from the gateway or receipt")
        if "upstream_request_sha256" in upstream:
            require(event.get("ingress_sha256") == upstream["upstream_request_sha256"],
                    "gateway outbound and engine inbound request digests differ")
        if "n" in event["observed"]:
            require(type(event["observed"]["n"]) is int, "invalid measured candidate count")
        if "ingress" in event:
            link["changed_controls"] = sorted(k for k in link["client"].keys() | event["ingress"].keys()
                                              if k not in link["client"] or k not in event["ingress"]
                                              or event["ingress"][k] != link["client"][k])
        link["capture_index"] = i
        link["missing"] = sorted(set(link["required_fields"]) - event["observed"].keys())
        if link["missing"]:
            link["missing_reason"] = "engine_field_missing"
        else:
            del link["missing_reason"]

    missing = sum(len(row["missing"]) for row in records)
    result = {"schema_version": SCHEMA_VERSION, "kind": "engine_evidence", "endpoint_requests": 0,
              "plan_sha256": run.plan["plan_sha256"], "report_sha256": run.report_sha256,
              "comparison_contract": identity(run.plan["model"]), "trace_header": header, "runtime_id": runtime,
              "gateway_sha256": canonical_hash(gateway), "capture": capture,
              "capture_sha256": canonical_hash(capture) if capture is not None else None,
              "revision_pinned": pinned, "records": records, "required": len(records),
              "matched": len(seen), "missing_fields": missing,
              "status": "ready" if records and not missing else "incomplete",
              "scope": "Final successful attempts for measured thinking fields. Completeness only. "
                       "Capture origin is supplied by the operator. No replay values are substituted."}
    validate_contract(result, "engine-evidence.schema.json")
    return result


def import_engine(run: SavedRun, gateway: Path, capture: Path | None, cluster: str | None = None) -> dict:
    data = read_object(capture, "engine-capture.schema.json") if capture else None
    return _join(run, read_object(gateway), data, cluster)


def read_engine(run: SavedRun, gateway: Path, evidence: Path, cluster: str | None = None) -> dict:
    data = read_object(evidence, "engine-evidence.schema.json")
    rebuilt = _join(run, read_object(gateway), data["capture"], cluster)
    # Older v1 files did not report the reason. Still verify the entire population and all values.
    if not any("missing_reason" in row for row in data["records"]):
        for row in rebuilt["records"]:
            row.pop("missing_reason", None)
    require(canonical_hash(rebuilt) == canonical_hash(data), "engine evidence no longer agrees with its inputs")
    return rebuilt


def measurements(data: dict) -> tuple[dict, dict]:
    capture = data["capture"]
    bound = {}
    if capture:
        for row in data["records"]:
            if row["capture_index"] is not None:
                event = capture["records"][row["capture_index"]]
                bound[row["trace_id"]] = {"trace_id": row["trace_id"], "request_sha256": row["request_sha256"],
                                          **event["observed"]}
    return {"source": capture["source"] if capture else None, "trace_header": data["trace_header"],
            "runtime_id": data["runtime_id"] or None, "sha256": canonical_hash(data)}, bound
