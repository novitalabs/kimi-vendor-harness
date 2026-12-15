"""Offline run review using archived evidence only, including prior v1 runs."""
from __future__ import annotations

from collections import Counter, defaultdict
from pathlib import Path

from .acceptance import assess
from .config import ConfigError, canonical_hash, workspace_root
from .deployment_evidence import declared_target, deployment_identity
from .e2e import evaluate
from .execution_plan import producer_identity
from .contracts import SCHEMA_VERSION, validate_contract
from .gateway import TRACE_HEADERS, correlate
from .platform_evidence import platform_evidence
from .reporting import evidence_lines, summarize, summary_lines
from .request_logs import annotate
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
    mismatches = []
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
            if recomputed and check["mismatches"]:
                mismatches.append({"item": key, "ordinal": receipt.ordinal, "case": check["case"],
                                   "fields": check["mismatches"]})
            if check["missing"]:
                missing[receipt.ordinal].update(check["missing"])
    return {"source": data["source"], "verification": "recomputed" if recomputed else "reference_only",
            "statuses": statuses, "mismatches": mismatches, "missing_requests": len(missing),
            "missing_fields": sum(len(fields) for fields in missing.values())}


def review(run: SavedRun, gateway: Path | None, thinking: Path | None,
           expected_cluster: str | None = None, *, engine: Path | None = None,
           observations: Path | None = None, deployment: Path | None = None,
           platform: Path | None = None, gate: str = "review", epp: Path | None = None,
           rust_logs: Path | None = None) -> dict:
    report = run.report
    if expected_cluster and not (gateway or deployment):
        raise ConfigError("arguments_invalid", "--expect-cluster requires gateway or deployment evidence")
    if platform and not gateway:
        raise ConfigError("arguments_invalid", "platform evidence requires a gateway export")
    raw_gateway = read_object(gateway) if gateway else None
    joined = correlate(run, raw_gateway, expected_cluster=expected_cluster) if gateway else None
    logs, log_hashes = None, {}
    if epp or rust_logs:
        if not gateway:
            raise ConfigError("arguments_invalid", "EPP and Rust log imports require gateway evidence")
        logs, log_hashes = annotate(joined, raw_gateway, epp, rust_logs)
    bound = None
    if engine:
        from .engine_evidence import read_engine
        if not gateway:
            raise ConfigError("arguments_invalid", "engine evidence requires gateway evidence")
        bound = read_engine(run, gateway, engine, expected_cluster)
        require(bound["gateway_sha256"] == canonical_hash(raw_gateway), "gateway changed during review")
    identity = deployment_identity(run, deployment, expected_cluster, bound) if deployment else None
    cluster = identity["cluster"] if identity else expected_cluster
    facts = platform_evidence(run, platform, raw_gateway, cluster) if platform else None
    if joined and (identity or facts):
        observed_cluster = (identity or facts)["cluster"]
        require(all(r.get("cluster") == observed_cluster for r in raw_gateway["records"] if r["attempt"]),
                "gateway and platform cluster differ")
    data, recomputed = _verification(run, thinking, gateway, engine, observations)
    focused = _thinking(run, data, bound, recomputed) if data else None
    acceptance = assess(run, gateway=joined, engine=bound, checked=data, recomputed=recomputed,
                        deployment=identity, platform=facts)
    selection = run.plan.get("selection")
    if selection is None and focused and recomputed:
        selection = {"requested_items": list(focused["statuses"])}
    summary = summarize(report["items"], report["results"], selection, report["stop_reason"])
    e2e = evaluate(run, summary, joined)
    acceptance["e2e_status"] = e2e["status"]
    status = report["status"]
    if any(x and x["status"] == "incomplete" for x in (joined, bound)) and status in {"observed", "passed"}:
        status = "incomplete"
    if focused and recomputed:
        states = set(focused["statuses"].values())
        if "failed" in states and status in {"passed", "observed", "incomplete"}:
            status = "failed"
        elif "incomplete" in states and status in {"passed", "observed"}:
            status = "incomplete"
    if gate == "e2e":
        status = e2e["status"]
    elif gate != "review" and report["status"] not in {"service_invalid", "execution_invalid", "failed"}:
        # A synthetic mismatch can fail a diagnostic without proving a deployment failure.
        strict = acceptance[gate + "_status"]
        status = status if strict == "passed" and status in {"incomplete", "failed"} else strict
    usage = Counter()
    for receipt in run.receipts:
        for field in ("prompt_tokens", "completion_tokens"):
            count = receipt.usage.get(field)
            if type(count) is int and count >= 0:
                usage[field] += count
    # Pin normalized inputs even if two exports would display the same counters.
    inputs = {"gateway": raw_gateway, "engine": bound, "thinking": data}
    hashes = {name: canonical_hash(value) for name, value in inputs.items() if value is not None}
    hashes.update(log_hashes)
    for name, evidence in (("deployment", identity), ("platform", facts)):
        if evidence:
            hashes[name] = evidence["sha256"]
    result = {"kind": "run_review", "schema_version": SCHEMA_VERSION, "endpoint_requests": 0, "status": status,
              "model": report["model"], "contract": report["contract"], "plan_sha256": report["plan_sha256"],
              "report_sha256": run.report_sha256, "wire_status": report["status"], "summary": summary,
              "gate_summary": report["gate_summary"], "official_suites": report["official_suites"],
              "client_requests": len(run.receipts), "reported_usage": dict(usage),
              "gateway": joined, "thinking": focused, "engine": bound, "gate": gate, "request_logs": logs,
              "declared_target": declared_target(run), "deployment": identity, "platform": facts,
              "acceptance": acceptance, "e2e": e2e, "evidence_sha256": hashes,
              "scope": "Archived endpoint evidence. A gateway join verifies correspondence only. "
                       "Supplied verification results are separate from the original verdict."}
    validate_contract(result, "run-review.schema.json")
    return result


def markdown(data: dict) -> str:
    lines = [f"# Run review · {data['model']}", "", f"Endpoint verdict **{data['wire_status']}**",
             f" · Client requests {data['client_requests']}", "", data["scope"], "",
             f"Plan `{data['plan_sha256']}`", "", *evidence_lines(data), *summary_lines(data["summary"])]
    acceptance = data["acceptance"]
    e2e = data["e2e"]
    counts = " · ".join(f"{key} {n}" for key, n in e2e["counts"].items())
    lines.extend(["", f"## End-to-end behavior · {e2e['status']}", "", e2e["scope"], "", counts,
                  "Unexecuted ordinals · " + (", ".join(map(str, e2e["unexecuted"])) or "none"),
                  "Observation-only successes · " + (", ".join(map(str, e2e["observations"])) or "none")])
    if e2e["diagnostic"]:
        lines.extend(["", "The plan declares a loopback target. Successful synthetic assertions are diagnostic only."])
    if e2e["findings"]:
        lines.extend(["", "| # | Case | Result | Triage | Affected items | Codes |", "|---:|---|---|---|---|---|"])
        for f in e2e["findings"]:
            lines.append(f"| {f['ordinal']} | {f['case']} | {f['status']} | {f['category']} | "
                         f"{', '.join(f['items']) or '—'} | {', '.join(f['codes']) or '—'} |")
    lines.extend(["", "## Acceptance", "", f"Review gate `{data['gate']}` · Result **{data['status']}**", "",
                  "| Scope | Status |", "|---|---|"])
    lines.extend(f"| {key.removesuffix('_status').replace('_', ' ')} | {value} |"
                 for key, value in acceptance.items() if key.endswith("_status"))
    needs = acceptance["measurements"]
    if needs["known"]:
        lines.extend(["", f"Model input evidence · {needs['required_requests']} eligible requests · "
                      f"{needs['missing_fields']} missing of {needs['required_fields']} required values."])
        if needs["missing_fields"]:
            lines.append("Missing fields · " + ", ".join(f"{k} × {v}" for k, v in needs["by_field"].items()))
            lines.append("Requests by reason · " + ", ".join(f"{k} × {v}" for k, v in needs["reasons"].items()))
    else:
        lines.extend(["", "This archive has no frozen observation list. Supply a checked engine import."])
    if acceptance["evidence_gaps"]:
        lines.extend(["", "Evidence gaps · " + ", ".join(acceptance["evidence_gaps"])])
    if acceptance["diagnostic"]:
        lines.extend(["", "**Diagnostic data present. This review cannot certify a deployment.**"])
    if target := data["declared_target"]:
        lines.extend(["", "## Declared target", ""])
        lines.extend(f"- {k} · `{v}`" for k, v in target.items())
    if identity := data["deployment"]:
        lines.extend(["", "## Deployment", "",
                      f"`{identity['deployment_id']}` · {identity['cluster']} · Manifest {identity['manifest_version']}",
                      f"Image `{identity['image_tag']}` · `{identity['image_digest']}`",
                      f"Snapshots {identity['before']} to {identity['after']} · Window checked {identity['window_checked']}",
                      f"Replicas {identity['replicas']} · Source link {identity['source_link']}",
                      f"Build revision `{(identity['build'] or {}).get('revision', 'unconfirmed')}`"])
    if facts := data["platform"]:
        lines.extend(["", "## Platform observations", "",
                      f"Source {facts['source']} · Matched {facts['matched']} · Supplemental evidence only."])
        for key, row in facts["items"].items():
            lines.append(f"- {key} · {row['coverage']} · Remaining {', '.join(row.get('missing', [])) or '—'}")
    lines.extend(["", "## Requirement decisions", "",
                  "| Item | Mandatory | E2E | Recorded | Reviewed | Evidence |", "|---|---|---|---|---|---|"])
    for row in acceptance["items"]:
        lines.append(f"| {row['id']} | {'yes' if row['mandatory'] else 'no'} | "
                     f"{e2e['items'].get(row['id'], '—')} | {row['original']} | {row['verdict']} | {row['basis']} |")
    lines.extend(["", "## Follow-up", "",
                  "Mandatory items without a pass · " + (", ".join(acceptance["blockers"]) or "none")])
    for key, names in acceptance["retest"].items():
        if names:
            lines.append(f"- {key.replace('_', ' ')} · {', '.join(names)}")
    if bound := data.get("engine"):
        capture = bound["capture"] or {}
        lines.extend(["", "## Engine evidence", "",
                      f"Source `{capture.get('source', 'none')}` · Revision `{capture.get('revision', 'unknown')}`",
                      f"Revision matches declared pin · {bound['revision_pinned']}",
                      f"Matched {bound['matched']} of {bound['required']} eligible requests. "
                      f"Missing measured fields {bound['missing_fields']}.",
                      "", "| # | Attempt | Client inner / outer | Gateway outer | Ingress inner / outer | Changed controls | Missing reason |",
                      "|---:|---:|---|---|---|---|---|"])
        observations = []
        for row in bound["records"]:
            i = row["capture_index"]
            event = capture["records"][i] if i is not None else {}
            fields = event.get("observed", {})
            ingress = event.get("ingress")
            arrival = ("unknown" if ingress is None else
                       f"{ingress.get('thinking', {}).get('effort', '—')} / {ingress.get('reasoning_effort', '—')}")
            client, upstream = row["client"], row["gateway"] or {}
            inner = client.get("thinking", {}).get("effort", "—")
            changed = (", ".join(row["changed_controls"]) or "none") if "changed_controls" in row else "unknown"
            lines.append(f"| {row['ordinal']} | {upstream.get('attempt', '—')} | "
                         f"{inner} / {client.get('reasoning_effort', '—')} | "
                         f"{upstream.get('upstream_reasoning_effort', 'unknown')} | {arrival} | {changed} | "
                         f"{row.get('missing_reason', '—')} |")
            keep = fields.get("normalized_keep")
            keep_text = ("unknown" if keep is None else "absent" if not keep["present"]
                         else "null" if keep["value"] is None else keep["value"])
            values = [fields.get(k, "unknown") for k in ("rendered_channel", "rendered_effort",
                      "temperature", "top_p", "presence_penalty", "frequency_penalty", "n")]
            values.insert(2, keep_text)
            cells = " | ".join("null" if v is None else str(v).replace("|", "\\|").replace("\n", " ") for v in values)
            observations.append(f"| {row['ordinal']} | {cells} | {', '.join(row['missing']) or '—'} |")
        lines.extend(["", "| # | Channel | Effort | Keep | Temperature | Top p | Presence | Frequency | n | Required values missing |",
                      "|---:|---|---|---|---:|---:|---:|---:|---:|---|", *observations])
    if focus := data["thinking"]:
        lines.extend(["", "## Recorded thinking verification", "",
                      f"Source `{focus['source'] or 'wire only'}` · {focus['verification']} · Missing "
                      f"{focus['missing_fields']} fields across {focus['missing_requests']} requests.", "",
                      "| Item | Status |", "|---|---|"])
        lines.extend(f"| {name} | {verdict} |" for name, verdict in focus["statuses"].items())
        if focus["mismatches"]:
            lines.extend(["", "### Mismatched measurements", ""])
            for mismatch in focus["mismatches"]:
                lines.append(f"- {mismatch['item']} · #{mismatch['ordinal']} {mismatch['case']} · "
                             f"{', '.join(mismatch['fields'])}")
    if logs := data["request_logs"]:
        lines.extend(["", "## Request diagnostics", "",
                      f"Unique final completion IDs · {logs['eligible']} · Missing {len(logs['missing_ids'])} "
                      f"· Ambiguous {len(logs['ambiguous_ids'])}"])
        if "epp_matched" in logs:
            lines.append(f"EPP lifecycles · {logs['epp_matched']}")
        if "rust" in logs:
            lines.append("Rust logs · " + ", ".join(f"{k} {v}" for k, v in logs["rust"].items()))
    if joined := data["gateway"]:
        lines.extend(["", "## Gateway evidence", "",
                      f"Matched {joined['matched']} · Missing {len(joined['missing'])} · "
                      f"Upstream traces {joined['upstream_traces']} · Attempts {joined['upstream_attempts']}", "",
                      "| # | Trace | Client | Upstream attempts | Clusters | Error rewritten | Final completion | EPP | Rust |",
                      "|---:|---|---:|---|---|---|---|---|---|"])
        for row in joined["requests"]:
            statuses = " → ".join(str(x) if x is not None else "unknown" for x in row["attempts"])
            epp = {True: "matched", False: "missing"}.get(row.get("epp_observed"), "—")
            rust = row.get("rust", {}).get("status", "—")
            completion = row["final"].get("upstream_completion_id", "—")
            lines.append(f"| {row['ordinal']} | `{row['trace_id']}` | {row['client_status']} | "
                         f"{statuses or 'no attempt'} | {', '.join(row['clusters']) or '—'} | "
                         f"{'yes' if row['error_rewritten'] else '—'} | `{completion}` | {epp} | {rust} |")
    return "\n".join(lines) + "\n"
