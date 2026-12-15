"""Offline run review using archived evidence only, including prior v1 runs."""
from __future__ import annotations

from collections import Counter, defaultdict
from pathlib import Path

from .config import ConfigError
from .contracts import SCHEMA_VERSION, validate_contract
from .gateway import TRACE_HEADERS, correlate
from .reporting import evidence_lines, summarize, summary_lines
from .saved_run import SavedRun, read_object, require


def _thinking(run: SavedRun, path: Path) -> dict:
    """Display a supplied verification separately. It cannot override the wire report."""
    data = read_object(path, "thinking-verification.schema.json")
    require(data["plan_sha256"] == run.plan["plan_sha256"] and data.get("contract") == run.plan["contract"]
            and data["model"] == run.plan["model"] and data["trace_header"] in TRACE_HEADERS,
            "thinking report belongs to another plan")
    index = run.by_trace(data["trace_header"])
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
            receipt = index.get(check["trace_id"])
            require(receipt and receipt.request_sha256 == check["request_sha256"]
                    and receipt.coordinate == tuple(check[k] for k in ("case", "repeat", "group", "step", "mode")),
                    "thinking check has no matching receipt")
            if check["missing"]:
                missing[receipt.ordinal].update(check["missing"])
    return {"source": data["source"], "statuses": statuses, "missing_requests": len(missing),
            "missing_fields": sum(len(fields) for fields in missing.values())}


def review(run: SavedRun, gateway: Path | None, thinking: Path | None,
           expected_cluster: str | None = None) -> dict:
    report = run.report
    if expected_cluster and not gateway:
        raise ConfigError("arguments_invalid", "--expect-cluster requires --gateway-evidence")
    joined = correlate(run, read_object(gateway), expected_cluster=expected_cluster) if gateway else None
    focused = _thinking(run, thinking) if thinking else None
    selection = run.plan.get("selection")
    if selection is None and focused:
        selection = {"requested_items": list(focused["statuses"])}
    summary = summarize(report["items"], report["results"], selection, report["stop_reason"])
    status = report["status"]
    if joined and joined["status"] == "incomplete" and status in {"observed", "passed"}:
        status = "incomplete"
    if focused:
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
              "gateway": joined, "thinking": focused,
              "scope": "Archived endpoint evidence. A gateway join verifies correspondence only. "
                       "Supplied verification results are separate from the original verdict."}
    validate_contract(result, "run-review.schema.json")
    return result


def markdown(data: dict) -> str:
    lines = [f"# Run review · {data['model']}", "", f"Endpoint verdict **{data['wire_status']}**",
             f" · Client requests {data['client_requests']}", "", data["scope"], "",
             f"Plan `{data['plan_sha256']}`", "", *evidence_lines(data), *summary_lines(data["summary"])]
    if focus := data["thinking"]:
        lines.extend(["", "## Recorded thinking verification", "",
                      f"Source `{focus['source'] or 'wire only'}` · Missing "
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
