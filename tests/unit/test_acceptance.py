"""Decision tables for mandatory engineering versus the full supplier review."""
from __future__ import annotations

import pytest

from novita_self_test.acceptance import assess
from novita_self_test.saved_run import SavedRun


@pytest.fixture
def review_input(tmp_path):
    plan = {"selection": {"requested_items": ["control"]}, "measurement_requirements": [],
            "target": {"gateway": "relay"},
            "items": [{"id": "control"}, {"id": "vendor", "method": "KVV:params"}]}
    report = {"status": "passed", "results": [], "stop_reason": None, "items": [
        {"id": "control", "mandatory": True, "entry": "wire", "verdict": "partial"},
        {"id": "vendor", "mandatory": True, "entry": "external", "verdict": "passed"}]}
    engine = {"status": "ready", "capture": {"source": "model_input"}, "records": [
        {"case": "c", "required_fields": ["rendered_channel"], "missing": []}]}
    measured = {"source": "model_input", "items": [{"id": "control", "status": "passed", "checks": [
        {"status": "passed", "case": "c", "missing": [], "mismatches": []}]}]}
    return {"run": SavedRun(plan, report, "f" * 64, [], tmp_path), "checked": measured, "recomputed": True,
            "engine": engine, "deployment": {"status": "consistent", "source": "platform"},
            "gateway": {"status": "ready", "source": "fusion"}, "platform": None}


def test_checked_model_input_and_external_verdict_have_independent_effects(review_input):
    positive = assess(**review_input)
    assert positive["acceptance_status"] == positive["engineering_status"] == "passed"
    assert positive["items"][0]["original"] == "partial"
    assert positive["selected_status"] == "passed"
    assert positive["source_link"] == "unconfirmed"
    review_input["run"].report["items"][1]["verdict"] = "failed"
    failed = assess(**review_input)
    assert failed["acceptance_status"] == failed["official_suite_status"] == "failed"
    assert failed["engineering_status"] == failed["selected_status"] == "passed"
    assert failed["blockers"] == ["vendor"]


@pytest.mark.parametrize("change", [
    lambda d: d.update(deployment=None),
    lambda d: d.update(gateway=None),
    lambda d: d["gateway"].update(status="incomplete"),
    lambda d: d["engine"]["capture"].update(source="loopback"),
    lambda d: d["checked"].update(source="loopback"),
    lambda d: d.update(recomputed=False),
    lambda d: d.update(engine=None),
    lambda d: d.update(checked=None, recomputed=False),
    lambda d: d.update(platform={"source": "loopback", "items": {}}),
    lambda d: d["run"].report.update(stop_reason="service_unavailable"),
])
def test_unverified_evidence_cannot_grant_acceptance(review_input, change):
    change(review_input)
    result = assess(**review_input)
    assert result["evidence_gaps"]
    assert result["engineering_status"] == result["acceptance_status"] == "incomplete"


def test_completeness_does_not_decide_a_model_mismatch(review_input):
    item = review_input["checked"]["items"][0]
    item.update(status="failed")
    item["checks"][0].update(status="failed", mismatches=["rendered_channel"])
    result = assess(**review_input)
    assert result["evidence_status"] == "ready"
    assert result["acceptance_status"] == result["model_input_status"] == "failed"
    assert result["retest"]["model_input_cases"] == ["c"]
    assert not result["retest"]["wire_cases"]


def test_measurements_cannot_repair_an_existing_http_failure(review_input):
    review_input["run"].report["items"][0]["verdict"] = "failed"
    result = assess(**review_input)
    assert result["selected_status"] == result["engineering_status"] == result["acceptance_status"] == "failed"
    assert result["items"][0]["basis"] == "wire"


def test_missing_deployment_preserves_retest_but_cannot_decide_acceptance(review_input):
    review_input["deployment"] = None
    item = review_input["checked"]["items"][0]
    item["status"] = "failed"
    item["checks"][0].update(status="failed", mismatches=["rendered_channel"])
    result = assess(**review_input)
    assert result["engineering_status"] == "incomplete"
    assert result["retest"]["model_input_cases"] == ["c"]
    assert result["items"][0]["basis"] == "wire"
