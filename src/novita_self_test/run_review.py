"""Offline run review using archived evidence only, including prior v1 runs."""
from __future__ import annotations

from collections import Counter, defaultdict
from pathlib import Path

from .config import ConfigError, canonical_hash, workspace_root
from .execution_plan import producer_identity
from .contracts import SCHEMA_VERSION, validate_contract
from .gateway import TRACE_HEADERS, correlate
from .reporting import evidence_lines, summarize, summary_lines
from .saved_run import SavedRun, read_object, require


def _verification(run, thinking, gateway, engine, observations):
    """Only a result rebuilt from its inputs can affect the review."""
    from .thinking_verification import check_reference, verify_thinking

    if engine and observations:
        raise ConfigError("arguments_invalid", "engine evidence and standalone observations are mutually exclusive")
    supplied = read_object(thinking, "thinking-verification.schema.json") if thinking else None
    if not (supplied or engine or observations):
        return None, False
    if supplied and "engine_evidence_sha256" in supplied:
        require(engine, "thinking verification needs its linked engine evidence")
    current = run.plan["producer"] == producer_identity(workspace_root())
    if not current or (supplied and supplied["source"] and not (engine or observations)):
        if observations:
            raise ConfigError("plan_drift", "recompute observations with the original producer")
        if supplied and current:
            require(supplied["observations_sha256"] and supplied["runtime_id"] and
                    run.plan["target"].get("runtime_id") in ("", None, supplied["runtime_id"]),
                    "standalone report has no matching observation identity")
            check_reference(run, supplied)
        return supplied, False
    if not supplied and engine and run.plan["target"].get("think_mode") != "kimi":
        return None, False
    verified = verify_thinking(run.directory, observations, engine=engine, gateway=gateway if engine else None)
    if supplied:
        require(canonical_hash(supplied) == canonical_hash(verified),
                "thinking result differs from the recorded measurements")
    return verified, True


def _thinking(run: SavedRun, data: dict, engine: dict | None, recomputed: bool) -> dict:
    require(data["plan_sha256"] == run.plan["plan_sha256"] and data.get("contract") == run.plan["contract"]
            and data["model"] == run.plan["model"] and data["trace_header"] in TRACE_HEADERS,
            "thinking report belongs to another plan")
    if engine or "engine_evidence_sha256" in data:
        require(engine and data.get("engine_evidence_sha256") == data["observations_sha256"] == canonical_hash(engine)
                and data["trace_header"] == engine["trace_header"]
                and data["source"] == (engine["capture"] or {}).get("source")
                and data["runtime_id"] == (engine["runtime_id"] or None), "thinking verification needs its linked engine evidence")
    index = run.by_trace(data["trace_header"])
    coordinates = {r.coordinate: r for r in run.receipts}
    rows = {x["id"]: x for x in run.report["items"]}
    statuses = {}
    missing = defaultdict(set)
    for item in data["items"]:
        key = item["id"]
        row = rows.get(key)
        require(key not in statuses and row and item["wire_verdict"] == row["verdict"]
                and item["mandatory"] == row["mandatory"], "inconsistent thinking item")
        statuses[key] = item["status"]
        for check in item["checks"]:
            coord = tuple(check[k] for k in ("case", "repeat", "group", "step", "mode"))
            receipt = coordinates.get(coord)
            require(receipt and receipt.request_sha256 == check["request_sha256"],
                    "thinking check has no matching receipt")
            if check["trace_id"] is None:
                require(receipt not in index.values() and not check["actual"] and check["missing"],
                        "untraced results can only identify gaps")
            else:
                require(index.get(check["trace_id"]) is receipt, "thinking trace refers to another request")
            if check["missing"]:
                missing[receipt.ordinal].update(check["missing"])
    return {"source": data["source"], "verification": "recomputed" if recomputed else "reference_only",
            "statuses": statuses, "missing_requests": len(missing),
            "missing_fields": sum(len(fields) for fields in missing.values())}


def review(run: SavedRun, gateway: Path | None, thinking: Path | None,
           expected_cluster: str | None = None, *, engine: Path | None = None,
           observations: Path | None = None) -> dict:
    report = run.report
    if expected_cluster and not gateway:
        raise ConfigError("arguments_invalid", "--expect-cluster requires --gateway-evidence")
    joined = correlate(run, read_object(gateway), expected_cluster=expected_cluster) if gateway else None
    bound = None
    if engine:
        from .engine_evidence import read_engine
        if not gateway:
            raise ConfigError("arguments_invalid", "engine evidence requires gateway evidence")
        bound = read_engine(run, gateway, engine, expected_cluster)
    data, recomputed = _verification(run, thinking, gateway, engine, observations)
    focused = _thinking(run, data, bound, recomputed) if data else None
    selection = run.plan.get("selection")
    if selection is None and focused:
        selection = {"requested_items": list(focused["statuses"])}
    summary = summarize(report["items"], report["results"], selection, report["stop_reason"])
    status = report["status"]
    if any(x and x["status"] == "incomplete" for x in (joined, bound)) and status in {"observed", "passed"}:
        status = "incomplete"
    if focused and recomputed:
        states = set(focused["statuses"].values())
        if "failed" in states and status in {"passed", "observed", "incomplete"}:
            status = "failed"
        elif "incomplete" in states and status in {"passed", "observed"}:
            status = "incomplete"
    usage = Counter()
    for receipt in run.receipts:
        for field in ("prompt_tokens", "completion_tokens"):
            count = receipt.usage.get(field)
            if type(count) is int and count >= 0:
                usage[field] += count
    result = {"kind": "run_review", "schema_version": SCHEMA_VERSION, "endpoint_requests": 0, "status": status,
              "model": report["model"], "contract": report["contract"], "plan_sha256": report["plan_sha256"],
              "report_sha256": run.report_sha256, "wire_status": report["status"], "summary": summary,
              "gate_summary": report["gate_summary"], "official_suites": report["official_suites"],
              "client_requests": len(run.receipts), "reported_usage": dict(usage),
              "gateway": joined, "thinking": focused, "engine": bound,
              "scope": "Archived endpoint evidence. A gateway join verifies correspondence only. "
                       "Supplied verification results are separate from the original verdict."}
    validate_contract(result, "run-review.schema.json")
    return result


def markdown(data: dict) -> str:
    lines = [f"# Run review · {data['model']}", "", f"Endpoint verdict **{data['wire_status']}**",
             f" · Client requests {data['client_requests']}", "", data["scope"], "",
             f"Plan `{data['plan_sha256']}`", "", *evidence_lines(data), *summary_lines(data["summary"])]
    if bound := data.get("engine"):
        capture = bound["capture"] or {}
        lines.extend(["", "## Engine evidence", "",
                      f"Source `{capture.get('source', 'none')}` · Revision `{capture.get('revision', 'unknown')}`",
                      f"Matched {bound['matched']} of {bound['required']} eligible requests. "
                      f"Missing measured fields {bound['missing_fields']}.",
                      "", "| Ordinal | Attempt | Client inner / outer | Fusion outer | Ingress inner / outer | Changed keys | Channel | Effort | Keep | Temperature | Missing |",
                      "|---:|---:|---|---|---|---|---|---|---|---:|---|"])
        for row in bound["records"]:
            i = row["capture_index"]
            event = capture["records"][i] if i is not None else {}
            fields = event.get("observed", {})
            ingress = event.get("ingress")
            arrival = ("unknown" if ingress is None else
                       f"{ingress.get('thinking', {}).get('effort', '—')} / {ingress.get('reasoning_effort', '—')}")
            keep = fields.get("normalized_keep")
            keep_text = "unknown" if not keep else str(keep.get("value", "removed"))
            client, upstream = row["client"], row["gateway"] or {}
            inner = client.get("thinking", {}).get("effort", "—")
            changed = (", ".join(row["changed_controls"]) or "none") if "changed_controls" in row else "unknown"
            lines.append(f"| {row['ordinal']} | {upstream.get('attempt', '—')} | "
                         f"{inner} / {client.get('reasoning_effort', '—')} | "
                         f"{upstream.get('upstream_reasoning_effort', 'unknown')} | {arrival} | {changed} | "
                         f"{fields.get('rendered_channel', 'unknown')} | {fields.get('rendered_effort', 'unknown')} | "
                         f"{keep_text} | {fields.get('temperature', 'unknown')} | {', '.join(row['missing']) or '—'} |")
    if focus := data["thinking"]:
        lines.extend(["", "## Recorded thinking verification", "",
                      f"Source `{focus['source'] or 'wire only'}` · {focus['verification']} · Missing "
                      f"{focus['missing_fields']} fields across {focus['missing_requests']} requests.", "",
                      "| Item | Status |", "|---|---|"])
        lines.extend(f"| {name} | {verdict} |" for name, verdict in focus["statuses"].items())
    if joined := data["gateway"]:
        lines.extend(["", "## Gateway evidence", "",
                      f"Matched {joined['matched']} · Missing {len(joined['missing'])} · "
                      f"Upstream traces {joined['upstream_traces']} · Attempts {joined['upstream_attempts']}", "",
                      "| # | Trace | Client | Upstream attempts | Clusters | Error rewritten |",
                      "|---:|---|---:|---|---|---|"])
        for row in joined["requests"]:
            statuses = " → ".join(str(x) if x is not None else "unknown" for x in row["attempts"])
            lines.append(f"| {row['ordinal']} | `{row['trace_id']}` | {row['client_status']} | "
                         f"{statuses or 'no attempt'} | {', '.join(row['clusters']) or '—'} | "
                         f"{'yes' if row['error_rewritten'] else '—'} |")
    return "\n".join(lines) + "\n"
