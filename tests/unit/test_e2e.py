"""Boundary cases for offline behavior reviews and exact-ID diagnostic joins."""
import json
from pathlib import Path

import pytest

from novita_self_test.config import ConfigError
from novita_self_test.e2e import evaluate
from novita_self_test.request_logs import annotate
from novita_self_test.saved_run import SavedRun


def review(states, *, observer=False, gateway="", stop=None):
    case = {"id": "case", "role": "observation" if observer else "gate"}
    units = [{"id": case["id"], "status": s, "problems": []} for s in states]
    run = SavedRun({"cases": [case], "target": {"gateway": gateway}},
                   {"results": units, "items": [], "stop_reason": stop}, "", (), Path("."))
    return evaluate(run, {"uncovered": []}, None)


@pytest.mark.parametrize("states,status", [
    ([], "incomplete"),
    (["passed", "passed"], "passed"),
    (["passed", "failed"], "failed"),
    (["failed", "service_invalid"], "service_invalid"),
    (["passed", "execution_invalid"], "execution_invalid"),
    (["passed", "inconclusive"], "incomplete"),
    (["passed", "not_run", "unsupported", "contract_unknown"], "incomplete"),
])
def test_all_selected_turns_and_repeats_matter(states, status):
    assert review(states)["status"] == status


def test_observations_and_diagnostic_loopbacks_cannot_certify_a_target():
    observed = review(["observed"], observer=True)
    assert observed["status"] == "observed" and observed["observations"] == [1]
    assert review(["observed", "failed"], observer=True)["status"] == "failed"
    assert review(["passed"], stop="service_unavailable")["status"] == "incomplete"
    assert review(["passed"], gateway="loopback")["status"] == "incomplete"
    with pytest.raises(ConfigError):
        review(["passed"], observer=True)
    with pytest.raises(ConfigError):
        review(["observed"])


def join(tmp_path, ids, lines):
    records = [dict(upstream_completion_id=k, upstream_status=200, attempt=1,
                    upstream_model="served", cluster="here") for k in ids]
    requests = [dict(ordinal=i, client_status=200, final=row) for i, row in enumerate(records, 1)]
    log = tmp_path / "rust.jsonl"
    log.write_text("\n".join(json.dumps(x) if isinstance(x, dict) else x for x in lines))
    summary, _ = annotate({"requests": requests}, {"records": records}, None, log)
    return summary, requests


def event(request, engine=None, **extra):
    fields = {"request_id": request, "model": "served", "engine_request_id": engine}
    return dict(message="chat completion finished", fields=fields, **extra)


def test_missing_or_duplicate_completion_ids_never_link_by_similarity(tmp_path):
    summary, rows = join(tmp_path, ["a", "a", None, "b", "c", "d"],
                         [event("a", "ignored"), event("b-extra", "other"), event("c"),
                          event("d", "p", role="prefill")])
    assert summary["eligible"] == 3
    assert summary["ambiguous_ids"] == [1, 2] and summary["missing_ids"] == [3]
    assert all("rust" not in row for row in rows[:3])
    assert summary["rust"] == {"missing": 1, "external_id_only": 1, "prefill_only": 1}


def test_ambiguous_engine_ids_and_role_combinations(tmp_path):
    summary, _ = join(tmp_path, ["a", "b", "c", "d"],
                      [event("a", "shared"), event("b", "shared"),
                       event("c", "p", role="prefill", pod_uid="same"),
                       event("c", "d", role="decode", pod_uid="same"),
                       event("d", "p2", role="prefill"), event("d", "e", role="engine")])
    assert summary["rust"] == {"ambiguous": 4}


@pytest.mark.parametrize("bad", [
    '{"message":"bad","message":"duplicate"}', 'broken private line',
    event("a", "engine", cluster="wrong"), event("a", "engine", role="invalid"),
    event("a", "unsafe id"), {**event("a"), "fields": {"request_id": "a", "model": "other"}},
])
def test_bad_logs_fail_without_echoing_request_data(tmp_path, bad):
    with pytest.raises(ConfigError) as failure:
        join(tmp_path, ["a"], [bad])
    assert "private" not in str(failure.value)


def test_explicit_epp_namespace_prevents_prefix_guessing(tmp_path):
    row = {"ordinal": 1, "id": "plain-id", "events": [
        {"action": "EPP received request"},
        {"action": "EPP sent request body response(s) to proxy", "target": "served"},
        {"action": "EPP sent response body back to proxy"},
    ]}
    path = tmp_path / "events.json"
    final = dict(attempt=1, upstream_status=200, upstream_completion_id="plain-id", upstream_model="served")
    gateway = {"records": [final]}
    joined = {"requests": [dict(ordinal=1, final=final, client_status=200)]}
    for namespace, expected in (("bare", 0), ("completion_id", 1)):
        path.write_text(json.dumps({"rows": [row], "id_format": namespace}))
        summary, _ = annotate(joined, gateway, path, None)
        assert summary["epp_matched"] == expected
    path.write_text(json.dumps({"rows": [row], "full_id_sequence_checked": False}))
    with pytest.raises(ConfigError):
        annotate(joined, gateway, path, None)
