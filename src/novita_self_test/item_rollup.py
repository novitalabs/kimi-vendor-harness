"""Roll endpoint case results up to official requirement items.

Pure functions: no HTTP, no I/O. The single job is to decide, for one
requirement row, whether this repository may claim anything at all. A row that
was not fully exercised must never read as passed — that honesty is the whole
reason the layer exists.
"""

from __future__ import annotations

from collections import Counter
from typing import Any

_BLOCKED_STATUSES = {"service_invalid", "execution_invalid", "contract_unknown", "unsupported", "not_run"}


def case_status(rows: list[dict]) -> str:
    """Worst status across one case's units, by contract severity.

    Shared with report comparison so a fix cannot hide behind a milder unit.
    """
    statuses = {row["status"] for row in rows}
    return next((status for status in ("service_invalid", "execution_invalid", "failed", "contract_unknown",
                                       "unsupported", "not_run", "inconclusive", "observed") if status in statuses),
                "passed")


def _witness_rows(item: dict, results_by_case: dict[str, list[dict]], selected: set[str]) -> list[dict]:
    rows = []
    for case_id in item.get("witnesses") or []:
        if case_id not in selected:
            continue
        units = results_by_case.get(case_id, [])
        rows.append({"case": case_id, "status": case_status(units) if units else "not_run",
                     "units": dict(sorted(Counter(unit["status"] for unit in units).items()))})
    return rows


def _suite_verdict(item: dict, suite_results: dict[str, dict]) -> dict[str, Any] | None:
    """A precision row's verdict, taken from the vendor suite that owns it.

    Relay a pass only on positive evidence from the official invocation.
    Preserve suite failures even when the checkout also has a different total.
    """
    method = item.get("method") or ""
    if not method.startswith("KVV:"):
        return None
    suite = method[len("KVV:"):]
    report = suite_results.get(suite)
    if report is None:
        return None
    codes = {problem.get("code") for problem in report.get("problems") or [] if isinstance(problem, dict)}
    summary = {"suite": suite, "status": report.get("status"), "counts": report.get("counts"),
               "official": report.get("official"), "revision": report.get("revision"),
               "comparable": report.get("comparable"), "match": report.get("match"),
               "mode": report.get("mode")}
    proof = report.get("provenance") or {}
    summary["invocation_sha256"] = proof.get("invocation_sha256")
    summary["identity_verified"] = proof.get("verified", False)
    if not report.get("executed") or "official_suite_lfs_unfetched" in codes:
        return {"suite": summary, "verdict": "not_run", "reason": "the suite was resolved but not executed"}
    if not report.get("counts"):
        return {"suite": summary, "verdict": "blocked", "reason": "the suite returned no usable tally"}
    if report.get("mode") == "endpoint_only":
        return {"suite": summary, "verdict": "partial", "reason": "endpoint-only diagnostics omit the official run"}
    if "official_suite_failed" in codes:
        return {"suite": summary, "verdict": "failed",
                "reason": f"the official suite reported failures: {report.get('counts')}"}
    if "official_suite_count_mismatch" in codes:
        return {"suite": summary, "verdict": "failed", "reason": "the suite reported a different pass/skip tally"}
    if "official_suite_not_comparable" in codes:
        return {"suite": summary, "verdict": "partial",
                "reason": "the suite ran, but this checkout does not collect the sheet's test count, "
                          "so its tally is not comparable to the official result"}
    if "official_suite_identity_unverified" in codes:
        return {"suite": summary, "verdict": "partial", "reason": "counts match, but the run identity is unverified"}
    counts, expected = report["counts"], report.get("official") or {}
    if (report.get("mode") == "official" and report.get("status") == "passed"
            and proof.get("verified") is True and report.get("revision") == proof.get("expected_revision")
            and expected and report.get("collected") == sum(counts.values()) == sum(expected.values())
            and all(counts.get(k, 0) == v for k, v in expected.items())
            and not report.get("unfetched_lfs")
            and report.get("exit_code") == 0 and not report.get("problems")
            and report.get("comparable") is True and report.get("match") is True):
        return {"suite": summary, "verdict": "passed",
                "reason": f"the official suite reproduced the sheet's counts at {report.get('revision')}"}
    return {"suite": summary, "verdict": "blocked", "reason": "the report lacks a confirmed official result"}


def item_verdict(item: dict, results_by_case: dict[str, list[dict]], selected: set[str],
                 suite_results: dict[str, dict] | None = None) -> dict[str, Any]:
    """One requirement row's verdict, with the reason it got that verdict."""
    declared = list(item.get("witnesses") or [])
    witnesses = _witness_rows(item, results_by_case, selected)
    missing = [case_id for case_id in declared if case_id not in selected]
    codes = sorted({problem["code"] for row in witnesses for unit in results_by_case.get(row["case"], [])
                    for problem in unit.get("problems", [])})
    base = {"id": item["id"], "group": item["group"], "mandatory": item["mandatory"],
            "entry": item["entry"], "coverage": item["coverage"],
            # The stage travels with the verdict so a reader who sees a failure
            # knows which pipeline page to open without going back to the YAML.
            "stage": item.get("stage"),
            "witnesses": witnesses, "missing_witnesses": missing, "codes": codes}

    if item["entry"] == "external":
        # The accuracy suites own their own verdict. This repository never
        # derives one — it can only relay what the suite itself reported.
        if resolved := _suite_verdict(item, suite_results or {}):
            return {**base, "verdict": resolved["verdict"], "reason": resolved["reason"],
                    "suite": resolved["suite"]}
        return {**base, "verdict": "external",
                "reason": "scored by an external suite; this repository only prints its entry point"}
    if item["coverage"] == "gap":
        return {**base, "verdict": "not_run",
                "reason": item.get("gap_reason") or "no exercising case exists"}
    if not witnesses:
        return {**base, "verdict": "not_run", "reason": "no witness case was selected in this plan"}

    statuses = {row["status"] for row in witnesses}
    if "failed" in statuses:
        verdict, reason = "failed", "witness case failed"
    elif statuses & _BLOCKED_STATUSES or "inconclusive" in statuses:
        verdict = "blocked"
        reason = "witness case did not produce a contract verdict"
    elif statuses <= {"passed", "observed"} and not missing and item["coverage"] == "wired":
        verdict = "observed" if "observed" in statuses else "passed"
        reason = "a witness is observation-only" if verdict == "observed" else "every declared witness passed"
    else:
        # Selected witnesses passed, but the row is not fully exercised: either
        # the plan selected a subset, or the coverage is only partial.
        verdict = "partial"
        reason = ("declared witnesses missing from this plan" if missing
                  else f"coverage is '{item['coverage']}', not full")
    return {**base, "verdict": verdict, "reason": reason}


def item_summary(documents: list[dict], cases: list[dict], results: list[dict],
                 suite_results: dict[str, dict] | None = None) -> dict[str, Any]:
    """Roll every requirement row into a verdict and aggregate the gate view."""
    selected = {case["id"] for case in cases}
    results_by_case: dict[str, list[dict]] = {}
    for row in results:
        results_by_case.setdefault(row["id"], []).append(row)
    items = [item_verdict(item, results_by_case, selected, suite_results)
             for document in documents for item in items_of(document)]
    mandatory = [row for row in items if row["mandatory"]]
    wired_mandatory = [row for row in mandatory if row["entry"] == "wire" and row["coverage"] != "gap"]
    failed = [row["id"] for row in wired_mandatory if row["verdict"] == "failed"]
    incomplete = [row["id"] for row in wired_mandatory if row["verdict"] not in {"passed", "failed"}]
    return {
        "items": items,
        "gate": {
            "status": "failed" if failed else "incomplete" if incomplete else "passed" if wired_mandatory else "not_selected",
            "required": len(wired_mandatory),
            "failures": failed,
            "gaps": incomplete,
            "external": [row["id"] for row in mandatory
                         if row["entry"] == "external" and row["verdict"] == "external"],
            "official_suites": [{"id": row["id"], "verdict": row["verdict"]}
                                for row in mandatory
                                if row["entry"] == "external" and row["verdict"] != "external"],
            "scope": "All mandatory wire rows with registered witnesses, including unselected rows. "
                     "External rows are judged by their own environment; when a vendor suite "
                     "report is supplied, its own result is relayed here and never re-derived.",
        },
    }


def items_of(document: dict) -> list[dict]:
    """Registry rows with the document revision attached, as plan rows carry them."""
    return [{**item, "revision": document["document"]["revision"],
             "document_source": document["document"]["source"]} for item in document["items"]]
