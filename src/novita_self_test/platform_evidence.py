"""Corroborate K3.1 platform exports with recorded HTTP and final upstream events."""
from __future__ import annotations

import hashlib
from collections import Counter
from pathlib import Path

from .capability_runtime import parse_reply
from .config import canonical_hash, safe_path, strict_json
from .deployment_evidence import bound_export
from .protocols import KIMI
from .saved_run import SavedRun, require

_CATEGORIES = ("text_chat", "image_chat", "text_claw", "image_claw")


def _http(run, receipt):
    result = run.report["results"][receipt.ordinal - 1]
    raw = safe_path(run.directory, result["evidence"]).read_bytes()
    require(hashlib.sha256(raw).hexdigest() == result["evidence_sha256"], "platform receipt changed")
    evidence = strict_json(raw.decode(), reject_duplicates=True)
    request, response = evidence["request"], evidence["response"]
    require(receipt.status == 200 and response and not response.get("incomplete")
            and not response.get("invalid_utf8") and isinstance(response.get("raw"), str)
            and hashlib.sha256(response["raw"].encode()).hexdigest() == response.get("raw_bytes_sha256"),
            "platform comparison needs a complete, byte-bound HTTP response")
    stream = receipt.coordinate[-1] == "stream"
    reply = parse_reply(200, response["raw"], stream=stream, n=request.get("n", 1), protocol=KIMI)
    require(not reply.errors and (not stream or reply.done), "unusable platform response")
    return request, reply


def _usage(record, models, request, reply, upstream):
    key = record["category"]
    image = any(isinstance(part, dict) and part.get("type") in {"image_url", "input_image"}
                for msg in request.get("messages", []) if isinstance(msg.get("content"), list)
                for part in msg["content"])
    require(image == key.startswith("image_") and models.get(key) == record["model_id"],
            "metered model or modality differs from the reviewed mapping")
    for field, wire in (("input_tokens", "prompt_tokens"), ("output_tokens", "completion_tokens")):
        require(type(record[field]) is int and type((reply.usage or {}).get(wire)) is int
                and record[field] == reply.usage[wire] == upstream.get(field),
                "metering needs matching HTTP, gateway and platform token counts")


def _trace(span):
    require(span["gateway_trace_id"] == span["server_trace_id"]
            and span["gateway_span_id"] == span["server_parent_span_id"] != span["server_span_id"],
            "OpenTelemetry trace or parent span mismatch")


def platform_evidence(run: SavedRun, path: Path, gateway: dict, cluster: str | None) -> dict:
    """Report only verified facts. These exports cannot rewrite the requirement registry."""
    require(run.plan["contract"]["protocol"] == KIMI.name, "platform export needs the K3.1 protocol")
    data = bound_export(run, path, "platform-evidence.schema.json", cluster)
    require(data["gateway_sha256"] == canonical_hash(gateway), "platform export belongs to a different gateway join")
    traces = run.by_trace(gateway["trace_header"])
    final = {r["trace_id"]: r for r in gateway["records"] if r["client_status"] is not None}
    ids = ("upstream_request_id", "upstream_completion_id")
    counts = Counter((k, a[k]) for a in gateway["records"] for k in ids if k in a)
    seen, spans, endings, billed = set(), set(), Counter(), {}
    models = data.get("metering_models", {})
    require(len(set(models.values())) == len(models), "ambiguous metering model IDs")
    for row in data["records"]:
        trace = row["trace_id"]
        upstream, receipt = final.get(trace), traces.get(trace)
        require(receipt and trace not in seen and row["request_sha256"] == receipt.request_sha256
                and upstream and upstream["upstream_status"] == 200 and receipt.status == 200
                and upstream.get("cluster") == data["cluster"]
                and type(row["attempt"]) is int and row["attempt"] == upstream["attempt"]
                and all(row[k].lower() not in {"none", "null"} and counts[k, row[k]] == 1
                        and upstream.get(k) == row[k] for k in ids if k in row),
                "platform record is not bound to one successful upstream attempt")
        seen.add(trace)
        if span := row.get("otel"):
            _trace(span)
            identity = (span["server_trace_id"], span["server_span_id"])
            require(identity not in spans, "duplicate platform span")
            spans.add(identity)
        if "usage" in row or "finish_reason" in row:
            request, reply = _http(run, receipt)
            if usage := row.get("usage"):
                _usage(usage, models, request, reply, upstream)
                bucket = billed.setdefault(usage["category"], Counter())
                bucket.update(requests=1, input_tokens=usage["input_tokens"], output_tokens=usage["output_tokens"])
            if reason := row.get("finish_reason"):
                require(reason in KIMI.abnormal_endings and reply.finish_reason == reason,
                        "extended finish reason differs from the archived response")
                endings[reason] += 1

    def coverage(measured, expected):
        return "complete" if measured == expected else "partial" if measured else "missing"

    return {"source": data["source"], "sha256": canonical_hash(data), "cluster": data["cluster"],
            "artifact_sha256": data["artifact_sha256"], "matched": len(seen),
            "items": {"工程验收5": {"coverage": "observed" if spans else "missing", "spans": len(spans)},
                      "工程验收6": {"coverage": coverage(set(billed), set(_CATEGORIES)), "usage": billed,
                                   "missing": sorted(set(_CATEGORIES) - billed.keys())},
                      "工程验收44": {"coverage": coverage(set(endings), KIMI.abnormal_endings), "reasons": endings,
                                    "missing": sorted(KIMI.abnormal_endings - endings.keys())}}}
