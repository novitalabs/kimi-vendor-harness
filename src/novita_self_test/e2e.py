"""Decide only the client-visible assertions of the selected endpoint scenarios."""
from __future__ import annotations

from collections import Counter, defaultdict

from .item_rollup import scoped_unit, wire_status
from .saved_run import SavedRun, require

UNEXECUTED = {"not_run", "unsupported", "contract_unknown"}


def _behavior(row: dict) -> str:
    """A partial contract may have complete HTTP witnesses and still need internal evidence."""
    if not row["witnesses"]:
        return "not_run"
    result = wire_status(row["witnesses"])
    if result in {"passed", "observed"} and row["missing_witnesses"]:
        return "incomplete"
    return result


def _category(unit: dict, route: dict | None, conflict: bool) -> str:
    # Routing context guides the next investigation. It cannot establish root cause.
    if unit.get("failure_class") in {"service_invalid", "service_unavailable", "rate_limited", "quota_exhausted"}:
        return "service"
    if unit["status"] in {"service_invalid", "execution_invalid"}:
        return "execution" if unit["status"] == "execution_invalid" else "service"
    if conflict:
        return "source_conflict"
    if route and not route["attempts"]:
        return "gateway_local"
    if route and route["error_rewritten"]:
        return "gateway_rewrite"
    return "inconclusive" if unit["status"] == "inconclusive" else "behavior"


def evaluate(run: SavedRun, summary: dict, gateway: dict | None) -> dict:
    """Reuse receipt-checked wire results, including scenario history and per-item scoping."""
    results = run.report["results"]
    counts = Counter(unit["status"] for unit in results)
    status = wire_status(results)
    diagnostic = run.plan["target"].get("gateway") == "loopback"
    if status in {"passed", "observed"}:
        if run.report["stop_reason"] or not results or (diagnostic and counts["passed"]):
            status = "incomplete"
        elif counts["passed"]:
            status = "passed"  # Observation-only units are listed separately.
    roles = {case["id"]: case["role"] for case in run.plan["cases"]}
    routes = {r["ordinal"]: r for r in (gateway or {}).get("requests", [])}
    conflicts = {n for c in summary.get("source_conflicts", []) for n in c["ordinals"]}
    items, witnesses = {}, defaultdict(list)
    for row in run.report["items"]:
        if row["entry"] == "wire":
            items[row["id"]] = _behavior(row)
            for witness in row["witnesses"]:
                witnesses[witness["case"]].append(row)
    findings, observations, unexecuted = [], [], []
    for ordinal, unit in enumerate(results, 1):
        state = unit["status"]
        if state in {"observed", "passed"}:
            require((roles[unit["id"]] == "observation") == (state == "observed") and not unit["problems"],
                    "a recorded success contradicts its role or problems")
            if state == "observed":
                observations.append(ordinal)
        elif state in UNEXECUTED:
            unexecuted.append(ordinal)
        else:
            affected = [item["id"] for item in witnesses[unit["id"]]
                        if scoped_unit(item, unit)["status"] not in {"passed", "observed"}]
            findings.append({"ordinal": ordinal, "case": unit["id"], "status": state, "items": affected,
                             "category": _category(unit, routes.get(ordinal), ordinal in conflicts),
                             "codes": sorted({p["code"] for p in unit["problems"]})})
    return {"status": status, "diagnostic": diagnostic, "counts": dict(sorted(counts.items())), "items": items,
            "observations": observations, "unexecuted": unexecuted, "uncovered": summary["uncovered"],
            "findings": findings, "scope": "Selected HTTP assertions across all modes, turns and repeats. "
            "Observation-only successes do not count as passes. Internal controls and supplier certification are separate."}
