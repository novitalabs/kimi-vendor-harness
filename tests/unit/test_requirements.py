"""Requirement registries and item selection: the join between docs and cases."""

from __future__ import annotations

import shutil

import pytest
import yaml

from novita_self_test.case_catalog import load_cases
from novita_self_test.config import ConfigError
from novita_self_test.execution_plan import create_plan
from novita_self_test.item_rollup import item_summary
from novita_self_test.requirements import (acceptance_gaps, load_documents, resolve_item_selectors,
                                           unmapped_cases, validate_documents, validate_report)

ROOT = __import__("pathlib").Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def documents():
    return load_documents("kimi-k31-pro", root=ROOT)


def test_every_registry_validates_against_the_catalog(documents):
    cases = load_cases(ROOT)
    assert validate_documents(documents, cases, root=ROOT) == []
    report = validate_report("kimi-k31-pro", root=ROOT)
    assert report["status"] == "passed" and report["endpoint_requests"] == 0


def test_registries_cover_the_official_documents_not_a_subset(documents):
    sources = {document["document"]["source"] for document in documents}
    assert sources == {"k31_serving_requirements", "k31_stream_spec", "k31_new_model_features"}
    # The stream spec's own row count: P0.1-18, P1.1-20, P2.1-3. Acceptance
    # ids are family-scoped now, so the official locator is what proves the
    # registry covers the document rather than a subset of it.
    stream = next(document for document in documents if document["document"]["source"] == "k31_stream_spec")
    locators = {item["source"].split()[0] for item in stream["items"]}
    assert {f"P0.{n}" for n in range(1, 19)} <= locators
    assert {f"P1.{n}" for n in range(1, 21)} <= locators
    assert {"P2.1", "P2.2", "P2.3"} <= locators
    assert len(stream["items"]) == 41
    assert len(documents) == 3


def test_a_witness_must_exist_in_the_catalog(documents):
    cases = load_cases(ROOT)
    broken = [{**document, "items": [dict(item) for item in document["items"]]} for document in documents]
    broken[0]["items"][0]["witnesses"] = ["no.such.case"]
    problems = validate_documents(broken, cases, root=ROOT)
    assert any(problem["message"] == "witness case does not exist" for problem in problems)


def test_a_gap_must_say_why_and_cannot_also_claim_witnesses(documents):
    cases = load_cases(ROOT)
    first = documents[0]["items"][0]
    broken = [{**documents[0], "items": [dict(first, coverage="gap", gap_reason=None)]}, *documents[1:]]
    messages = {problem["message"] for problem in validate_documents(broken, cases, root=ROOT)}
    assert "a gap needs a reason" in messages

    claimed = [{**documents[0], "items": [dict(first, coverage="gap", gap_reason="why",
                                               witnesses=["共享-assemble-04"])]}, *documents[1:]]
    messages = {problem["message"] for problem in validate_documents(claimed, cases, root=ROOT)}
    assert "a gap cannot also claim witness cases" in messages


def test_partial_coverage_must_describe_what_is_missing(documents):
    cases = load_cases(ROOT)
    first = dict(documents[0]["items"][0], coverage="partial")
    first.pop("notes", None)
    messages = {problem["message"] for problem in
                validate_documents([{**documents[0], "items": [first]}, *documents[1:]], cases, root=ROOT)}
    assert "partial coverage must say what is missing" in messages


def test_mandatory_gaps_are_reported_as_data_not_as_lint_failure(documents):
    """A permanently unreachable requirement must stay visible, not force a demotion."""
    report = validate_report("kimi-k31-pro", root=ROOT)
    assert report["status"] == "passed"
    gaps = {row["id"] for row in report["mandatory_gaps"]}
    # These cannot be exercised by an endpoint harness at all.
    assert {"精度验收-toolcall_thinking_effort-max", "精度验收-deepswe",
            "精度验收-kimi-code-bench", "精度验收-capacity"} <= gaps
    # A gap explains itself with a reason; a partial row explains what is still
    # missing in notes. Either is a stated limitation, never silence.
    assert all(row["reason"] or row["notes"] or row["method"] for row in acceptance_gaps(documents))


def test_item_selectors_expand_to_witnesses_and_respect_union_semantics(documents):
    cases = load_cases(ROOT)
    remaining, expanded = resolve_item_selectors(["item:工程验收24"], documents, cases)
    assert remaining == [] and expanded == ["共享-assemble-04"]

    remaining, expanded = resolve_item_selectors(["item:工程验收14", "smoke"], documents, cases)
    assert remaining == ["smoke"] and expanded == ["共享-usage-02"]


def test_unknown_item_selector_suggests_instead_of_selecting_nothing(documents):
    with pytest.raises(ConfigError) as exc:
        resolve_item_selectors(["item:工程验收999"], documents, load_cases(ROOT))
    assert exc.value.code == "selector_not_found"
    assert any(suggestion.startswith("工程验收") for suggestion in exc.value.expected["suggestions"])


def test_an_item_without_witnesses_refuses_rather_than_planning_zero_cases(documents):
    with pytest.raises(ConfigError) as exc:
        resolve_item_selectors(["item:精度验收-toolcall_thinking_effort-max"], documents, load_cases(ROOT))
    assert exc.value.code == "item_not_witnessed"
    assert exc.value.expected["items"][0]["entry"] == "external"


def test_plan_carries_the_registry_and_freezes_it(documents):
    plan = create_plan(model="kimi-k31-pro", selectors=["item:工程验收24"], root=ROOT)
    assert plan["schema_version"] == 1
    assert plan["contract"]["model_id"] == plan["model"]
    assert plan["contract"]["vendor"] == "moonshot"
    assert [document["revision"] for document in plan["documents"]] == [d["document"]["revision"] for d in documents]
    row = next(item for item in plan["items"] if item["id"] == "工程验收24")
    assert row["selected_witnesses"] == ["共享-assemble-04"]
    assert any(path.startswith("sources/requirements/kimi-k31-pro/") for path in plan["inputs"])
    assert plan["plan_sha256"]


@pytest.mark.parametrize("filters,expected", [
    (["item:工程验收26"], {"共享-assemble-03", "共享-assemble-05"}),
    (["item:工程验收26", "item:工程验收27"], {"共享-assemble-05"}),
    (["item:工程验收2[46]", "stage:assemble"], {"共享-assemble-03", "共享-assemble-04", "共享-assemble-05"}),
])
def test_item_filters_accept_any_witness_per_filter_and_intersect_filters(filters, expected):
    plan = create_plan(model="kimi-k31-pro", selectors=["all"], filters=filters, root=ROOT)
    assert {case["id"] for case in plan["cases"]} == expected


def test_an_unwitnessed_item_cannot_hide_behind_an_earlier_selector(documents):
    with pytest.raises(ConfigError) as exc:
        resolve_item_selectors(["item:工程验收24", "item:工程验收5"], documents, load_cases(ROOT))
    assert exc.value.code == "item_not_witnessed"


def test_every_case_answers_to_a_requirement_row(documents):
    """The atlas is complete: no case is orphaned from an official requirement."""
    cases = load_cases(ROOT)
    assert unmapped_cases(documents, cases) == []
    assert len(cases) == 145


def test_unmapped_is_reported_as_data_not_a_lint_failure(documents):
    """A new case without a row must be visible, not silently absorbed."""
    cases = load_cases(ROOT) + [{"id": "brand.new.case"}]
    report = validate_report("kimi-k31-pro", root=ROOT)
    assert report["status"] == "passed"
    assert unmapped_cases(documents, cases) == ["brand.new.case"]


def verdict_for(documents, item_id, results, selected):
    cases = [{"id": case_id} for case_id in selected]
    rollup = item_summary(documents, cases, results)
    return next(row for row in rollup["items"] if row["id"] == item_id)


def test_verdict_precedence_is_honest(documents):
    passed = [{"id": "共享-assemble-04", "status": "passed"}]
    failed = [{"id": "共享-assemble-04", "status": "failed", "problems": [{"code": "utf8_replacement_char"}]}]
    assert verdict_for(documents, "工程验收24", passed, ["共享-assemble-04"])["verdict"] == "passed"
    assert verdict_for(documents, "工程验收24", failed, ["共享-assemble-04"])["verdict"] == "failed"
    # A witness that could not run is not a pass.
    blocked = [{"id": "共享-assemble-04", "status": "inconclusive"}]
    assert verdict_for(documents, "工程验收24", blocked, ["共享-assemble-04"])["verdict"] == "blocked"
    service = [{"id": "共享-assemble-04", "status": "service_invalid"}]
    assert verdict_for(documents, "工程验收24", service, ["共享-assemble-04"])["verdict"] == "blocked"


def test_a_subset_selection_cannot_report_a_full_pass(documents):
    """工程验收26 has two witnesses; selecting one must not read as fully exercised."""
    only_one = verdict_for(documents, "工程验收26", [{"id": "共享-assemble-05", "status": "passed"}],
                           ["共享-assemble-05"])
    assert only_one["verdict"] == "partial"
    assert only_one["missing_witnesses"] == ["共享-assemble-03"]


def test_external_and_gap_rows_never_claim_a_pass(documents):
    assert verdict_for(documents, "精度验收-toolcall_thinking_effort-max", [], [])["verdict"] == "external"
    assert verdict_for(documents, "工程验收44", [], [])["verdict"] == "not_run"


def test_gate_includes_mandatory_rows_without_cases(documents):
    rollup = item_summary(documents, [{"id": "共享-assemble-04"}],
                          [{"id": "共享-assemble-04", "status": "passed"}])
    gate = rollup["gate"]
    assert gate["required"] == sum(1 for document in documents for item in document["items"]
                                   if item["mandatory"] and item["entry"] == "wire")
    assert {"工程验收5", "工程验收6", "工程验收44"} <= set(gate["gaps"])
    assert "精度验收-toolcall_thinking_effort-max" in gate["external"]
    assert gate["failures"] == []


def test_item_ids_do_not_collide_across_documents(documents):
    seen = {}
    for document in documents:
        for item in document["items"]:
            assert item["id"] not in seen, f"{item['id']} repeats across {seen.get(item['id'])} and its own file"
            seen[item["id"]] = document["document"]["revision"]
    assert len(seen) == sum(len(document["items"]) for document in documents)


def test_registry_rejects_a_document_source_that_is_not_pinned(tmp_path):
    for name in ("schemas", "eval", "knowledge", "profiles", "sources", "src"):
        shutil.copytree(ROOT / name, tmp_path / name, ignore=shutil.ignore_patterns("__pycache__"))
    for name in ("pyproject.toml", "uv.lock"):
        shutil.copyfile(ROOT / name, tmp_path / name)
    path = tmp_path / "sources/requirements/kimi-k31-pro/stream-2026-12-08/items.yaml"
    registry = yaml.safe_load(path.read_text())
    registry["document"]["source"] = "no_such_provenance_key"
    path.write_text(yaml.safe_dump(registry))
    report = validate_report("kimi-k31-pro", root=tmp_path)
    assert report["status"] == "failed"
    assert any("provenance" in problem["message"] for problem in report["problems"])


def test_error_codes_come_from_witness_problems_and_are_distinct(documents):
    units = [{"id": "工程验收1-01", "status": "failed",
              "problems": [{"code": c} for c in ["http_status_mismatch", "response_invalid"]]}] * 2
    row = verdict_for(documents, "工程验收1", units, ["工程验收1-01"])
    assert row["codes"] == ["http_status_mismatch", "response_invalid"]

def test_p0_p1_gate_uses_all_leaf_witnesses_including_gaps(documents):
    rows = {r["id"]: r for doc in documents for r in doc["items"]}
    required = [r for r in rows.values() if r["source"].startswith(("P0.", "P1."))]
    assert len(required) == 38 and all(r["mandatory"] for r in required)
    assert all(not r["mandatory"] for r in rows.values() if r["source"].startswith("P2."))
    parent = rows["工程验收8"]
    assert set(parent["aggregate_of"]) == {r["id"] for r in required}
    assert set(parent["witnesses"]) == {w for r in required for w in r.get("witnesses", [])}
    selected = parent["witnesses"]
    assert len(set(selected)) == len(selected)
    results = [{"id": key, "status": "passed"} for key in selected]
    assert verdict_for(documents, parent["id"], results, selected)["verdict"] == "partial"
    for key in ("工程验收48-01", "工程验收51-01"):
        row = next(r for r in results if r["id"] == key)
        row["status"] = "failed"
        assert verdict_for(documents, parent["id"], results, selected)["verdict"] == "failed"
        row["status"] = "passed"


def test_shared_optional_id_failure_preserves_independent_assertions(documents):
    from novita_self_test.reporting import summarize
    from novita_self_test.target_contract import gate_summary
    case = {"id": "共享-assemble-02", "steps": [{}], "modes": ["stream"]}
    result = {"id": case["id"], "status": "failed", "problems": [{"code": "stream_id_format_invalid"}]}
    roll = item_summary(documents, [case], [result])
    rows = {r["id"]: r for r in roll["items"]}
    assert rows["工程验收52"]["verdict"] == "failed" and rows["工程验收47"]["verdict"] == "passed"
    assert rows["工程验收8"]["verdict"] == "partial"
    assert not roll["gate"]["failures"] and roll["gate"]["status"] == "incomplete"
    assert gate_summary([case], [result], 1, roll["items"])["status"] == "passed"
    diag = summarize(roll["items"], [result], None, None)
    assert diag["problems"][0]["units"][0]["items"] == ["工程验收52"]
    assert result["status"] == "failed"  # the raw wire verdict never changes
    result["problems"].append({"code": "response_invalid", "actual": {"code": "stream_envelope_changed"}})
    roll = item_summary(documents, [case], [result])
    assert set(roll["gate"]["failures"]) == {"工程验收8", "工程验收34"}
    assert gate_summary([case], [result], 1, roll["items"])["status"] == "failed"
    result["problems"][-1] = {"code": "output_truncated"}
    assert verdict_for(documents, "工程验收47", [result], [case["id"]])["verdict"] == "blocked"
    result["problems"][-1] = {"code": "unclassified"}
    assert verdict_for(documents, "工程验收47", [result], [case["id"]])["verdict"] == "failed"


def test_claimed_assertions_belong_to_the_failure_registry(documents):
    codes = {r["code"] for r in yaml.safe_load((ROOT / "knowledge/failures.yaml").read_text())["codes"]}
    for doc in documents:
        for item in doc["items"]:
            assert set(item.get("assertions", [])) <= codes


def test_conflicts_are_visible_at_the_affected_steps_only(documents):
    from novita_self_test.reporting import summarize, summary_lines
    results = [{"id": "工程验收1-01", "step": step, "status": "failed" if step < 2 else "passed",
                "problems": [{"code": "http_status_mismatch"}] if step < 2 else []} for step in range(3)]
    rollup = item_summary(documents, [{"id": "工程验收1-01"}], results)
    summary = summarize(rollup["items"], results, None, None)
    assert len(summary["source_conflicts"]) == 1
    dispute = summary["source_conflicts"][0]
    assert dispute["ordinals"] == [1, 2] and dispute["rule"]["reference"] == "KVV:params"
    assert "工程验收1" in rollup["gate"]["failures"]
    assert "KVV:params" in "\n".join(summary_lines(summary))
