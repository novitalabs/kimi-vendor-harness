"""Human and machine views of a run. No request dispatch or changes to verdicts."""
from __future__ import annotations

from collections import Counter, defaultdict

from .item_rollup import scoped_unit


def _scope(rows: list[dict]) -> dict:
    return {"ids": [row["id"] for row in rows],
            "mandatory": [row["id"] for row in rows if row["mandatory"]],
            "verdicts": dict(sorted(Counter(row["verdict"] for row in rows).items()))}


def summarize(items: list[dict], results: list[dict], selection: dict | None, stop_reason: str | None) -> dict:
    """One diagnostic per code, with links to every affected unit and official row."""
    requested = set((selection or {}).get("requested_items", []))
    affected = defaultdict(list)
    for item in items:
        for witness in item["witnesses"]:
            affected[witness["case"]].append(item)
    problems = defaultdict(list)
    for n, result in enumerate(results, 1):
        for code in sorted({p["code"] for p in result.get("problems", [])}):
            problems[code].append({"ordinal": n, "case": result["id"],
                                   "items": [item["id"] for item in affected[result["id"]]
                                             if any(p["code"] == code for p in scoped_unit(item, result)["problems"])],
                                   "evidence": result.get("evidence")})
    conflicts = []
    for item in items:
        for rule in item.get("conflicts", []):
            ordinals = [n for n, result in enumerate(results, 1) if result["id"] == rule["case"]
                        and result.get("step") in rule["steps"] and result["status"] != "not_run"]
            if ordinals:
                conflicts.append({"item": item["id"], "rule": rule, "ordinals": ordinals})
    eligible = [i for i in items if i["entry"] == "wire" and i["coverage"] != "gap"]
    return {"requested": _scope([i for i in items if i["id"] in requested]),
            "touched": _scope([i for i in items if i["witnesses"]]),
            "registry": _scope(eligible),
            **({"source_conflicts": conflicts} if conflicts else {}),
            "uncovered": [i["id"] for i in items if i["mandatory"] and i["entry"] == "wire" and i["coverage"] == "gap"],
            "problems": [{"code": code, "units": units} for code, units in sorted(problems.items())],
            "retest": {"stop_reason": stop_reason,
                       **{status: sorted({r["id"] for r in results if r["status"] == status})
                          for status in ("failed", "inconclusive", "not_run")}}}


def evidence_lines(data: dict) -> list[str]:
    gate = data["gate_summary"]
    items = gate.get("items", {})
    lines = ["## Recorded evidence", "",
             f"Selected case gate **{gate['status']}** · Required wire items **{items.get('status', 'not_selected')}**", ""]
    if not data["official_suites"]:
        return [*lines, "No native vendor suite reports were supplied.", ""]
    lines.extend(["| Vendor suite | Baseline | Pytest | HTTP service faults | Sheet tally match |",
                  "|---|---|---|---:|---|"])
    for row in data["official_suites"]:
        suite = row["suite"] + ("/" + row["focus"] if row.get("focus") else "")
        http = row.get("http") or {}
        faults = http.get("service_faults") if http.get("observed") else "unknown"
        match = "unavailable" if row.get("match") is None else str(row["match"]).lower()
        lines.append(f"| {suite} | {row.get('baseline_state', 'legacy')} | "
                     f"{row.get('pytest_status') or 'unavailable'} | {faults} | {match} |")
    return [*lines, "", "A matching tally alone cannot establish vendor certification.", ""]


def summary_lines(summary: dict) -> list[str]:
    lines = ["## Requirement coverage", "", "| Scope | Rows | Mandatory | Wire verdicts |",
             "|---|---:|---:|---|"]
    for key, label in (("requested", "Requested items"), ("touched", "Shared witnesses included"),
                       ("registry", "All registered wire rows with cases")):
        group = summary[key]
        counts = ", ".join(f"{k} {v}" for k, v in group["verdicts"].items())
        lines.append(f"| {label} | {len(group['ids'])} | {len(group['mandatory'])} | {counts or '—'} |")
    if summary["uncovered"]:
        lines += ["", "Mandatory wire rows without cases include " + ", ".join(summary["uncovered"]) + "."]
    if summary.get("source_conflicts"):
        lines += ["", "## Conflicting source requirements", "",
                  "Wire verdicts follow the document. Check the independent vendor evidence before attribution."]
        for conflict in summary["source_conflicts"]:
            rule = conflict["rule"]
            refs = ", ".join(f"#{n}" for n in conflict["ordinals"])
            lines.append(f"- {conflict['item']} · {rule['field']} · {refs} · {rule['document']} "
                         f"{rule['reference']} · {rule['alternative']}")
    if summary["problems"]:
        lines += ["", "## Problems by code", ""]
        for group in summary["problems"]:
            lines.append(f"- **`{group['code']}`**")
            for row in group["units"]:
                ref = f"#{row['ordinal']} {row['case']}"
                affected = ", ".join(row["items"]) or "no mapped row"
                lines.append(f"  - {ref} → {affected}")
    retest = summary["retest"]
    lines += ["", f"Failed cases {len(retest['failed'])} · Inconclusive {len(retest['inconclusive'])}"
              f" · Not run {len(retest['not_run'])}", ""]
    if retest["stop_reason"]:
        lines.append(f"Stopped on `{retest['stop_reason']}`. Resolve the stop before making a new plan.")
    return lines
