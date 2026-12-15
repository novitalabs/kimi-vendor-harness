"""Offline comparisons/retest selection: no network, retries or stale-plan reuse."""
from __future__ import annotations

from collections import Counter
from pathlib import Path

from .config import ConfigError, canonical_hash, strict_json
from .contracts import SCHEMA_VERSION, validate_contract
from .item_rollup import case_status, item_verdict, scoped_unit, wire_status


def scenario_identity(case: dict, plan: dict) -> str:
    # Source files/paths/target/runtime are not logical test identity. Fixture bytes are.
    steps = []
    for step in case["steps"]:
        value = dict(step)
        if "request_fixture" in value:
            value["fixture_sha256"] = plan.get("inputs", {}).get(value.pop("request_fixture"))
        steps.append(value)
    contract = {key: case.get(key) for key in ("id", "modes", "max_output_tokens", "role", "stage", "obligation", "required_features", "missing_requirements")}
    contract.update(steps=steps, model=plan["model"], contract=plan.get("contract"), profile_sha256=plan.get("profile_sha256"),
                    token_parameter=plan.get("execution", {}).get("token_parameter"),
                    think_mode=(plan.get("target") or {}).get("think_mode"), producer=plan.get("producer"))
    return canonical_hash(contract)


def scenario_bindings(plan: dict, prepared: list) -> dict[str, dict[str, str]]:
    """Bind compiled templates (without the route alias), assertions and evaluator separately."""
    if not plan.get("producer", {}).get("evaluation_sha256"):
        return {}
    requests, assertions = {}, {}
    for unit in prepared:
        key = unit.case["id"]
        coord = (unit.repeat, unit.group, unit.step_index, unit.mode)
        body = {k: v for k, v in unit.request.items() if k != "model"}
        requests.setdefault(key, []).append((coord, canonical_hash(body), unit.step.get("continue_from")))
        assertions.setdefault(key, []).append((coord, canonical_hash(unit.expect)))
    specification = {**plan, "producer": None}
    return {case["id"]: {"specification": scenario_identity(case, specification),
                         "requests": canonical_hash(requests.get(case["id"], [])),
                         "assertions": canonical_hash(assertions.get(case["id"], [])),
                         "evaluation": plan["producer"]["evaluation_sha256"]} for case in plan["cases"]}


def _scenario_difference(a: dict, b: dict, key: str) -> str | None:
    left = a.get("scenario_inputs", {}).get(key)
    right = b.get("scenario_inputs", {}).get(key)
    if (left is not None or right is not None
            or "scenario_inputs" in a or "scenario_inputs" in b
            or any((r.get("producer") or {}).get("evaluation_sha256") for r in (a, b))):
        if not left or not right:
            return "missing_semantic_identity"
        for report, parts in ((a, left), (b, right)):
            if (canonical_hash(parts) != report.get("scenario_sha256", {}).get(key)
                    or parts["evaluation"] != report.get("producer", {}).get("evaluation_sha256")):
                return "inconsistent_semantic_identity"
        for section in ("requests", "assertions", "specification", "evaluation"):
            if left[section] != right[section]:
                return section + "_changed"
        return None
    # Strict legacy fallback. Never infer equivalence from a matching test name.
    digest = a.get("scenario_sha256", {}).get(key)
    if not digest or b.get("scenario_sha256", {}).get(key) != digest:
        return "scenario_changed"
    return None


def load_report(path: Path) -> dict:
    try:
        value = strict_json(path.read_text(encoding="utf-8"), reject_duplicates=True)
        validate_contract(value, "report.schema.json", read_archive=True)
    except (OSError, ValueError, ConfigError) as exc:
        raise ConfigError("report_invalid", "cannot load endpoint report") from exc
    # Standalone report consumers (including compare and --failed-from) lack the plan.
    # They can still detect contradictions between the top level and the units.
    if value["schema_version"] == SCHEMA_VERSION:
        counts = dict(Counter(r["status"] for r in value["results"]))
        if value["status"] != wire_status(value["results"]) or value["gate_summary"]["result_counts"] != counts:
            raise ConfigError("run_evidence_invalid", "report totals differ from the recorded units")
    return value


def failed_ids(report: dict) -> list[str]:
    if report.get("stop_reason") or report.get("status") in {"service_invalid", "execution_invalid"}:
        return []  # Resolve invalid execution first; don't turn its tail into retries.
    return sorted({row["id"] for row in report["results"] if row["status"] in {"failed", "inconclusive", "not_run"}})


def unit_key(row: dict) -> tuple:
    return tuple(row.get(key, default) for key, default in (("repeat", -1), ("group", -1), ("step", -1), ("mode", "")))


def _transition(before: dict, after: dict) -> str:
    if before["status"] == "failed" and after["status"] == "passed":
        return "fixed"
    if before["status"] in {"passed", "observed"} and after["status"] == "failed":
        return "regressed"
    codes = lambda row: sorted(problem["code"] for problem in row.get("problems", []))
    return "unchanged" if before["status"] == after["status"] and codes(before) == codes(after) else "changed_evidence"


def _engine(report: dict) -> dict:
    """The engine revision a run was produced against, as the caller declared it."""
    declared = (report.get("engine") or {}).get("repos")
    if declared is None:
        declared = ((report.get("target") or {}).get("source_targets") or [])
    return {entry.get("repo", ""): {"repo": entry.get("repo", ""), "branch": entry.get("branch") or "",
                                    "commit": entry.get("commit") or ""}
            for entry in declared or []}


def same_contract(baseline: dict, candidate: dict) -> bool:
    # Two legacy reports retain their former behavior. A new report must
    # never inherit a legacy verdict or an unrelated vendor's local ids.
    return (baseline.get("schema_version") == candidate.get("schema_version")
            and baseline.get("model") == candidate.get("model")
            and (baseline.get("target") or {}).get("think_mode") == (candidate.get("target") or {}).get("think_mode")
            and baseline.get("contract") == candidate.get("contract"))


def _target(report: dict) -> dict:
    target = report.get("target") or {}
    return {k: target[k] for k in ("engine", "engine_version", "gateway", "served_model", "deployment_id", "runtime_id")
            if target.get(k)}


def target_delta(baseline: dict, candidate: dict) -> dict:
    """Build provenance across two runs.

    A different engine build does not make units incomparable — comparing across
    builds is exactly how a fix is verified. It must, however, be visible, and an
    unpinned revision must not read as "same build".
    """
    before, after = _engine(baseline), _engine(candidate)
    targets = {"baseline_target": _target(baseline), "candidate_target": _target(candidate)}
    if not same_contract(baseline, candidate):
        return {**targets, "comparable": False, "engine": {"baseline": before, "candidate": after},
                "changed": [], "unpinned": [], "engine_unknown": not before and not after,
                "warning": "Report formats, contracts or dialects differ. No fixes or regressions can be inferred."}
    changed, unpinned = [], []
    for repo in sorted(set(before) | set(after)):
        left, right = before.get(repo, {}), after.get(repo, {})
        for field in ("branch", "commit"):
            if left.get(field) != right.get(field):
                changed.append({"repo": repo, "field": field,
                                "baseline": left.get(field), "candidate": right.get(field)})
        for side, value in (("baseline", left), ("candidate", right)):
            if not value.get("commit"):
                unpinned.append({"repo": repo, "side": side})
    if not before and not after:
        return {**targets, "comparable": True, "engine": {"baseline": {}, "candidate": {}},
                "changed": [], "unpinned": [], "engine_unknown": True,
                "warning": "Neither report declares an engine source revision. Target labels are caller-supplied."}
    return {**targets, "comparable": True, "engine": {"baseline": before, "candidate": after},
            "changed": changed, "unpinned": unpinned, "engine_unknown": False,
            "warning": ("Same specification, different build: a fix or regression may be attributed to the engine change."
                        if changed else "No declared engine change between the two runs.")}


def _same_item_evidence(baseline: dict, candidate: dict, left: dict, right: dict, comparable: set[str]) -> bool:
    if left.get("suite") or right.get("suite"):
        a, b = left.get("suite") or {}, right.get("suite") or {}
        return (bool(a.get("revision")) and a.get("mode") == "official"
                and a.get("identity_verified", True) and b.get("identity_verified", True)
                and all(a.get(k) == b.get(k) for k in ("suite", "revision", "mode", "invocation_sha256")))
    if not baseline.get("contract"):
        return True  # Legacy, unbound reports had no witness bindings.
    if any(left.get(key) != right.get(key) for key in ("aggregate_of", "other_assertions", "conflicts")):
        return False
    ids = {w["case"] for w in left.get("witnesses", [])}
    return bool(ids) and ids <= comparable and ids == {w["case"] for w in right.get("witnesses", [])}


def item_delta(baseline: dict, candidate: dict, comparable: set[str] | None = None) -> list[dict]:
    """An item may claim a fix only when each witness can be compared."""
    if not same_contract(baseline, candidate):
        return []
    if comparable is None:
        comparable = _comparable_cases(_changes(baseline, candidate, "all")) if baseline.get("contract") else set()
    before = {row["id"]: row for row in baseline.get("items") or []}
    after = {row["id"]: row for row in candidate.get("items") or []}
    rows = []
    for item_id in sorted(set(before) & set(after)):
        a, b = before[item_id], after[item_id]
        left, right = a["verdict"], b["verdict"]
        if left == right:
            continue
        matched = _same_item_evidence(baseline, candidate, a, b, comparable)
        # The native regression population may be verified while the sheet row stays partial.
        native_pass = left == "partial" and (a.get("suite") or {}).get("status") == "passed"
        rows.append({"id": item_id, "before": left, "after": right,
                     "transition": "fixed" if matched and left == "failed" and right == "passed"
                     else "regressed" if matched and (native_pass or left in {"passed", "observed"}) and right == "failed"
                     else "changed_evidence"})
    return rows


def _index(report: dict) -> tuple[dict, set[str]]:
    groups = {}
    for row in report["results"]:
        groups.setdefault(row["id"], []).append(row)
    invalid = set()
    planned = sum(u["status"] not in {"unsupported", "contract_unknown"} for u in report["results"])
    sent = planned - sum(u["status"] == "not_run" for u in report["results"])
    if planned != report.get("planned_requests", planned) or sent != report.get("actual_requests", sent):
        invalid.update(groups)
    for key, rows in groups.items():
        if (len({unit_key(r) for r in rows}) != len(rows)
                or any(any(type(r.get(k)) is not int or r[k] < 0 for k in ("repeat", "group", "step"))
                       or r.get("mode") not in {"stream", "nonstream"} for r in rows)):
            invalid.add(key)
        if report.get("schema_version") == 1 and any(
            r["status"] in {"passed", "observed", "failed", "inconclusive"}
            and (not r.get("evidence_sha256") or not r.get("evidence")) for r in rows
        ):
            invalid.add(key)
        if "repeat" in report and (len(rows) < report["repeat"]
                                   or {r.get("repeat") for r in rows} != set(range(report["repeat"]))):
            invalid.add(key)
    # Compare the saved rollup to the actual units. A stale summary cannot certify a repair.
    for item in report.get("items", []):
        if item.get("entry") == "wire" and report.get("schema_version") == 1:
            selected = [w["case"] for w in item["witnesses"]]
            declared = selected + item["missing_witnesses"]
            derived = item_verdict({**item, "witnesses": declared}, groups, set(groups))
            if (derived["verdict"] != item["verdict"] or len(set(declared)) != len(declared)
                    or derived["missing_witnesses"] != item["missing_witnesses"]):
                invalid.update(declared)
        for w in item.get("witnesses", []):
            key = w["case"]
            rows = [scoped_unit(item, u) for u in groups.get(key, [])]
            if (not rows or ("status" in w and w["status"] != case_status(rows))
                    or ("units" in w and w["units"] != dict(Counter(r["status"] for r in rows)))):
                invalid.add(key)
    return groups, invalid


def _changes(baseline: dict, candidate: dict, scope: str) -> list[dict]:
    left, invalid_left = _index(baseline)
    right, invalid_right = _index(candidate)
    changes = []
    ids = set(right) | set(candidate.get("scenario_sha256", {})) | invalid_right
    if scope == "all":
        ids.update(set(left) | set(baseline.get("scenario_sha256", {})) | invalid_left)
    for key in sorted(ids):
        a, b = left.get(key, []), right.get(key, [])
        indexed_a, indexed_b = {unit_key(row): row for row in a}, {unit_key(row): row for row in b}
        reason = None
        if not same_contract(baseline, candidate):
            reason = "contract_or_dialect"
        elif not a or not b:
            reason = "missing_results"
        elif key in invalid_left or key in invalid_right or indexed_a.keys() != indexed_b.keys():
            reason = "unit_mismatch"
        else:
            reason = _scenario_difference(baseline, candidate, key)
        units = []
        if reason is None:
            for coord in sorted(indexed_a):
                before, after = indexed_a[coord], indexed_b[coord]
                units.append({"repeat": coord[0], "group": coord[1], "step": coord[2], "mode": coord[3],
                              "before": before["status"], "after": after["status"], "transition": _transition(before, after),
                              "before_codes": sorted(p["code"] for p in before.get("problems", [])),
                              "after_codes": sorted(p["code"] for p in after.get("problems", []))})
        transitions = {unit["transition"] for unit in units}
        transition = ("not_comparable" if reason else "regressed" if "regressed" in transitions
                      else "fixed" if case_status(a) == "failed" and case_status(b) == "passed"
                      else "changed_evidence" if transitions - {"unchanged"} else "unchanged")
        changes.append({"id": key, "before": case_status(a) if a else None, "after": case_status(b) if b else None,
                        "transition": transition, "units": units, "reason": reason,
                        "candidate_evidence": [row["evidence"] for row in b if "evidence" in row]})
    return changes


def _comparable_cases(changes: list[dict]) -> set[str]:
    return {c["id"] for c in changes if c["transition"] != "not_comparable"}


def compare(baseline: dict, candidate: dict, *, scope: str = "all") -> dict:
    if scope not in {"all", "candidate"}:
        raise ConfigError("comparison_scope_invalid", "comparison scope must be all or candidate")
    changes = _changes(baseline, candidate, scope)
    items = item_delta(baseline, candidate, _comparable_cases(changes))
    external = {i["id"] for r in (baseline, candidate) for i in r.get("items", []) if i.get("suite")}
    uncertain = {"service_invalid", "execution_invalid", "contract_unknown", "unsupported", "not_run", "inconclusive"}
    incomplete = (not changes or any(row["transition"] == "not_comparable"
                   or any(unit["before"] in uncertain or unit["after"] in uncertain for unit in row["units"])
                   for row in changes)
                   or any(row["id"] in external and row["transition"] == "changed_evidence" for row in items))
    regressed = any(row["transition"] == "regressed" for row in changes + items)
    status = "failed" if regressed else "incomplete" if incomplete else "passed"
    omitted = sorted({r["id"] for r in baseline["results"]} - {r["id"] for r in candidate["results"]})
    return {"schema_version": SCHEMA_VERSION, "kind": "report_comparison", "status": status, "endpoint_requests": 0,
            "baseline_run": baseline["run_dir"], "candidate_run": candidate["run_dir"], "changes": changes,
            "baseline_producer": baseline.get("producer"), "candidate_producer": candidate.get("producer"),
            "baseline_status": baseline.get("status"), "candidate_status": candidate.get("status"),
            "summary": {"cases": dict(Counter(x["transition"] for x in changes)),
                        "items": dict(Counter(x["transition"] for x in items)),
                        "unchanged_failed": sum(x["transition"] == "unchanged" and x["after"] == "failed" for x in changes),
                        "not_retested": len(omitted)},
            "target_delta": target_delta(baseline, candidate), "item_delta": items,
            "scope": scope, "not_retested": omitted, "retest_case_ids": failed_ids(candidate),
            "warning": "Comparison covers regressions only. Check candidate_status and remaining failures separately. No tests were rerun."}
