"""Independent facts about the same requests must be necessary and sufficient."""
import copy
import json

import pytest

from novita_self_test.capability_runtime import Reply, _outcome, assert_reply
from novita_self_test.case_catalog import load_cases
from novita_self_test.requirements import load_documents, validate_documents
from novita_self_test.thinking_verification import _check, _item


@pytest.fixture(scope="module")
def cases():
    return {c["id"]: c for c in load_cases()}


@pytest.fixture(scope="module")
def rows():
    return {i["id"]: i for d in load_documents("kimi-k31-pro") for i in d["items"]}


def test_temperature_negative_includes_falsey_and_mode_dependent_values(cases):
    steps = cases["工程验收1-01"]["steps"]
    assert {s["request"]["temperature"] for s in steps} == {0, 0.6, 0.7}
    for s in steps:
        assert s["request"]["thinking"]["type"] == "enabled"
        assert s["expect"] == {"status": 400, "error_object": True, "error_parameter": "temperature"}


def test_rejected_multi_candidate_must_identify_n(cases):
    exp = cases["共享-validate-02"]["steps"][0]["expect"]
    for error, status in [({"message": "temperature must be 1"}, "inconclusive"),
                          ({"message": "invalid request body"}, "inconclusive"),
                          ({"message": "n must be 1"}, "passed"),
                          ({"message": "request invalid", "param": "n"}, "passed"),
                          ({"message": "n must be 1", "param": "temperature"}, "inconclusive"),
                          ({"message": None}, "failed")]:
        r = Reply(400, json.dumps({"error": error}))
        issues = assert_reply(r, exp, [])
        assert _outcome(r, exp, issues)[0] == status
        if status == "inconclusive":
            assert {e["code"] for e in issues} == {"rejection_cause_unconfirmed"}


def test_required_observations_cover_different_ways_of_omitting_controls(rows, cases):
    def checks(i):
        row = rows[f"工程验收{i}"]
        assert row["coverage"] == "partial" and row["mandatory"] and row["entry"] == "wire"
        return {(rule["case"], rule.get("step", 0)): rule["expect"] for rule in row["model_checks"]}
    assert checks(1)["共享-validate-01", 0]["temperature"] == 1.0
    assert checks(10)["共享-validate-01", 0]["rendered_effort"] == "max"
    assert checks(11)["共享-validate-01", 0] == dict(temperature=1, top_p=.95, presence_penalty=0, frequency_penalty=0, n=1)
    assert checks(11)["共享-sample-02", 0]["temperature"] == .6
    assert "temperature" not in cases["共享-sample-02"]["steps"][0]["request"]
    for step, tier in enumerate(("low", "high")):
        for name in ("工程验收58-01", "工程验收58-02"):
            assert checks(58)[name, step]["rendered_effort"] == tier
    for name in ("共享-sample-08", "共享-sample-09"):
        assert checks(58)[name, 0] == {"rendered_channel": "response", "rendered_effort": None}
    assert checks(59)["工程验收59-01", 0]["normalized_keep"] == {"present": False}
    for name in ("共享-validate-01", "共享-normalize-02", "工程验收59-02"):
        assert checks(59)[name, 0]["normalized_keep"] == {"present": True, "value": "all"}


def test_model_check_binding_cannot_drift_silently():
    docs = load_documents("kimi-k31-pro")
    cases = load_cases()
    for patch in [{"case": "不存在"}, {"step": 9}, {"case": "共享-sample-01"}]:
        changed = copy.deepcopy(docs)
        row = next(i for d in changed for i in d["items"] if i["id"] == "工程验收58")
        row["model_checks"][0].update(patch)
        problems = validate_documents(changed, cases)
        assert any("model_checks" in p["path"] for p in problems)


@pytest.mark.parametrize("field,expected,measured,verdict", [
    ("temperature", .6, .6000000238418579, "passed"), ("top_p", .95, .949999988, "passed"),
    ("temperature", 1., .999, "failed"), ("n", 1, True, "failed"), ("n", 1, 1., "failed"),
    ("presence_penalty", 0, 0., "passed"), ("frequency_penalty", 0, .1, "failed"),
    ("rendered_effort", "high", "low", "failed"), ("rendered_effort", None, None, "passed"),
    ("rendered_effort", None, "none", "failed"),
])
def test_model_input_comparison_is_type_aware(field, expected, measured, verdict):
    assert _check({}, {field: measured}, {field: expected})["status"] == verdict
    assert _check({}, {}, {field: expected})["status"] == "incomplete"


@pytest.mark.parametrize("wire,want", [("not_run", "incomplete"), ("service_invalid", "incomplete"),
                                      ("failed", "failed"), ("inconclusive", "incomplete")])
def test_model_checks_never_rescue_a_wire_failure(rows, wire, want):
    row = rows["工程验收1"]
    results = {"工程验收1-01": [{"status": wire}], "共享-validate-01": [{"status": "passed"}]}
    measurements = {("共享-validate-01", 0): [({}, {"temperature": 1., "rendered_channel": "think"})]}
    assert _item(row, set(row["witnesses"]), results, measurements)["status"] == want
