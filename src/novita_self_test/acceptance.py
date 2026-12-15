"""Conservative review of a saved deployment, independent of its original HTTP verdict."""
from __future__ import annotations

from collections import Counter

from .report_comparison import failed_ids
from .saved_run import SavedRun


def _status(values) -> str:
    states = set(values)
    if "failed" in states:
        return "failed"
    return "passed" if states == {"passed"} else "incomplete"


def _measurements(run: SavedRun, engine: dict | None) -> tuple[dict, set[str]]:
    """Count each missing field once per receipt. Do not infer measurements from controls."""
    required = run.measurement_requests()
    if engine is not None:
        records = engine["records"]
    else:
        records = [{"case": run.report["results"][ordinal - 1]["id"], "required_fields": fields,
                    "missing": fields, "missing_reason": "engine_evidence_not_supplied"}
                   for ordinal, fields in required.items()]
    pending = [r for r in records if r["missing"]]
    fields = Counter(field for row in pending for field in row["missing"])
    missing = Counter(r.get("missing_reason", "unclassified") for r in pending)
    return {"known": engine is not None or "measurement_requirements" in run.plan,
            "required_requests": len(records), "missing_requests": len(pending),
            "required_fields": sum(len(r["required_fields"]) for r in records),
            "missing_fields": sum(fields.values()), "by_field": dict(sorted(fields.items())),
            "reasons": dict(sorted(missing.items()))}, {r["case"] for r in pending}


def assess(run: SavedRun, *, gateway, engine, checked, recomputed, deployment, platform) -> dict:
    """Aggregate mandatory engineering, official suite and external obligations separately."""
    report, plan = run.report, run.plan
    source = (checked or {}).get("source")
    diagnostic = (plan["target"].get("gateway") == "loopback" or source == "loopback"
                  or ((engine or {}).get("capture") or {}).get("source") == "loopback"
                  or any(x and x["source"] == "loopback" for x in (deployment, platform, gateway)))
    identity = deployment["status"] if deployment else "unconfirmed"
    gateway_status = gateway["status"] if gateway else "not_supplied"
    gateway_ok = gateway_status == "ready" or (not gateway and not plan["target"].get("gateway"))
    real = (recomputed and source == "model_input" and bool(engine) and not diagnostic
            and identity == "consistent" and gateway_status == "ready")
    model_items = {r["id"]: r for r in (checked or {}).get("items", []) if r["checks"]}
    checks = [c for r in model_items.values() for c in r["checks"]]
    model_status = _status(c["status"] for c in checks) if checks else "unmeasured"
    if checked and not recomputed:
        model_status = "reference_only"
    elif source and not real:
        model_status = "diagnostic"
    measurements, collect = _measurements(run, engine)
    platform_rows = (platform or {}).get("items", {})
    requested = set((plan.get("selection") or {}).get("requested_items", []))
    suites = {i["id"] for i in plan["items"] if (i.get("method") or "").startswith("KVV:")}
    rows = []
    for item in report["items"]:
        key = item["id"]
        wire = item["verdict"]
        verdict, basis = wire, "wire"
        if item["entry"] == "external":
            basis = "official_suite" if key in suites else "external"
        elif key in platform_rows:
            # A corroborated platform observation does not install a new contract rule.
            basis = "platform_supplement"
        elif real and key in model_items and wire in {"passed", "partial"}:
            verdict, basis = model_items[key]["status"], "model_input"
        rows.append({"id": key, "mandatory": item["mandatory"], "entry": item["entry"],
                     "original": wire, "verdict": verdict, "basis": basis})

    mandatory = [r for r in rows if r["mandatory"]]
    engineering = _status(r["verdict"] for r in mandatory if r["entry"] == "wire")
    official = _status(r["verdict"] for r in mandatory if r["basis"] == "official_suite")
    external = [r["verdict"] for r in mandatory if r["entry"] == "external"]
    selected = _status(r["verdict"] for r in rows if r["id"] in requested)
    issues = {
        "execution_stopped": bool(report["stop_reason"]) or report["status"] in {"service_invalid", "execution_invalid"},
        "deployment_unconfirmed": identity != "consistent",
        "gateway_incomplete": not gateway_ok,
        "diagnostic_only": diagnostic,
        "observation_scope_unknown": not measurements["known"],
        "missing_model_input": bool(measurements["missing_fields"]),
        "unverified_model_input": bool(engine and (engine["status"] != "ready" or not real))
                                  or bool(checked and (not recomputed or (checks and not real))),
    }
    evidence_gaps = [key for key, unmet in issues.items() if unmet]
    evidence = "incomplete" if evidence_gaps else "ready"
    engineering_gate = _status([engineering, "incomplete" if evidence_gaps else "passed"])
    combined = _status([engineering_gate, *external])
    failed_measurements = {c["case"] for c in checks if c["mismatches"]} if recomputed else set()
    if recomputed:
        collect.update(c["case"] for c in checks if c["missing"])
    # A measured mismatch warrants investigation even if the deployment proof is incomplete.
    # Only an authoritative measurement can change a requirement's acceptance verdict.
    retriable = sorted(failed_measurements)
    if not real:
        collect.update(failed_measurements)
    return {"wire_status": report["status"], "selected_status": selected,
            "deployment_identity_status": identity, "source_link": (deployment or {}).get("source_link", "unconfirmed"),
            "gateway_status": gateway_status, "evidence_status": evidence, "model_input_status": model_status,
            "engineering_status": engineering_gate, "official_suite_status": official,
            "external_status": _status(external) if external else "not_applicable",
            "acceptance_status": combined, "diagnostic": diagnostic,
            "blockers": [r["id"] for r in mandatory if r["verdict"] != "passed"],
            "items": rows, "measurements": measurements, "evidence_gaps": evidence_gaps,
            "retest": {"wire_cases": failed_ids(report), "model_input_cases": retriable,
                       "collect_evidence": sorted(collect),
                       "external_items": [r["id"] for r in mandatory if r["entry"] == "external"
                                          and r["verdict"] != "passed"]}}
