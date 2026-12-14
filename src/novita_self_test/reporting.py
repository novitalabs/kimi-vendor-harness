"""Human and machine views of a run. No request dispatch or changes to verdicts."""
from __future__ import annotations

from collections import Counter, defaultdict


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
            affected[witness["case"]].append(item["id"])
    problems = defaultdict(list)
    for n, result in enumerate(results, 1):
        for code in sorted({p["code"] for p in result.get("problems", [])}):
            problems[code].append({"ordinal": n, "case": result["id"],
                                   "items": affected[result["id"]], "evidence": result.get("evidence")})
    eligible = [i for i in items if i["entry"] == "wire" and i["coverage"] != "gap"]
    return {"requested": _scope([i for i in items if i["id"] in requested]),
            "touched": _scope([i for i in items if i["witnesses"]]),
            "registry": _scope(eligible),
            "uncovered": [i["id"] for i in items if i["mandatory"] and i["entry"] == "wire" and i["coverage"] == "gap"],
            "problems": [{"code": code, "units": units} for code, units in sorted(problems.items())],
            "retest": {"stop_reason": stop_reason,
                       **{status: sorted({r["id"] for r in results if r["status"] == status})
                          for status in ("failed", "inconclusive", "not_run")}}}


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
