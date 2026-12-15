"""End-to-end CLI control flow with in-memory HTTP and verifier doubles only."""
from __future__ import annotations

import json
import secrets
import subprocess
from pathlib import Path

import pytest

from novita_self_test import suite
from novita_self_test.capability_runtime import CapabilityClient, parse_reply
from novita_self_test.cli import main


@pytest.fixture
def local(tmp_path, monkeypatch, capsys):
    access = tmp_path / "service.json"
    access.write_text(json.dumps({"model_family": "kimi-k31-pro", "served_model": "fixture",
                                  "api_key_env": "OFFLINE_HARNESS_TEST", "base_url": "https://fixture.invalid/v1",
                                  "headers": {}, "think_mode": "kimi"}))
    monkeypatch.setenv("NVST_RESULTS_ROOT", str(tmp_path / "output"))
    monkeypatch.setenv("OFFLINE_HARNESS_TEST", secrets.token_hex(20))

    def cli(code, *args):
        rc = main(list(map(str, args)))
        result = json.loads(capsys.readouterr().out)
        assert rc == code, result.get("error") or result.get("status")
        return result

    return cli, access


def test_service_stop_preserves_direct_failure_and_blocks_tail(local, monkeypatch):
    cli, access = local
    calls = []
    def unavailable(self, request, **kwargs):
        calls.append(request)
        return parse_reply(503, '{"error":{"message":"busy"}}', stream=False)

    monkeypatch.setattr(CapabilityClient, "call", unavailable)
    r = cli(1, "run", "--execute", "--service-access", access,
            "--select", "工程验收1-01", "--select", "工程验收11-01")
    assert r["stop_reason"] == "service_unavailable"
    assert r["summary"]["retest"]["failed"] == ["工程验收1-01"]
    assert r["summary"]["retest"]["not_run"] == ["工程验收1-01", "工程验收11-01"]
    failure = cli(2, "plan", "--failed-from", Path(r["run_dir"]) / "report.json", "--repeat", "1")
    assert failure["error"]["code"] == "retest_service_stopped"
    assert len(calls) == r["actual_requests"] == 1 and failure["endpoint_requests"] == 0


def test_official_regression_even_when_wire_is_unchanged(local, tmp_path, monkeypatch):
    cli, access = local
    (tmp_path / "tests/params").mkdir(parents=True)
    monkeypatch.setattr(suite, "checkout_revision", lambda root: "28399351e21dfb5ed94d509c7fb1874b1fea7d20")
    monkeypatch.setattr(suite, "checkout_clean", lambda root: True)
    manifest = suite.policy(suite.load_profile("kimi-k31-pro"), "regression")
    monkeypatch.setattr(suite, "inputs", lambda _: {k: manifest[k] for k in ("dataset_sha256", "lock_sha256")})
    monkeypatch.setattr(suite, "collect_breakdown", lambda *a: {
        "collected": 19, "offline": 0, "endpoint": 19, "node_sha256": manifest["collections"]["params"]["sha256"]})
    monkeypatch.setattr(suite, "observations", lambda _: {
        "statuses": {"200": 17, "400": 14}, "service_faults": 0, "parameters": suite.parameter_matrix(), "observed": True, "versions": {"pytest": "test"}})

    def success(self, request, **kwargs):
        raw = {"model": "fixture", "id": "sample", "object": "chat.completion", "created": 1,
               "choices": [{"index": 0, "message": {"role": "assistant", "content": "OK",
                                                    "reasoning_content": "example"}, "finish_reason": "stop"}]}
        return parse_reply(200, json.dumps(raw), stream=False)

    monkeypatch.setattr(CapabilityClient, "call", success)
    reports = []
    for rc, count in [(0, b"19 passed"), (1, b"1 failed, 18 passed")]:
        path = tmp_path / f"mock-{rc}.json"
        with monkeypatch.context() as m:
            m.setattr(suite.subprocess, "run", lambda args, **kw: subprocess.CompletedProcess(args, rc, count, b""))
            cli(rc, "suite", "run", "--suite", "params", "--checkout", tmp_path,
                "--service-access", access, "--execute", "--out", path)
        r = cli(0, "run", "--execute", "--select", "共享-validate-01",
                "--service-access", access, "--suite-report", path)
        assert r["official_suites"][0]["provenance"]["verified"]
        review = cli(0, "report", "--run-dir", r["run_dir"])
        assert review["gate_summary"] == r["gate_summary"]
        assert review["official_suites"] == r["official_suites"]
        assert review["official_suites"][0]["pytest_status"] == ("passed" if rc == 0 else "failed")
        reports.append(Path(r["run_dir"]) / "report.json")
    compared = cli(1, "compare", "--baseline", reports[0], "--candidate", reports[1])
    assert compared["candidate_status"] == "passed"
    assert compared["changes"][0]["transition"] == "unchanged"
    assert compared["item_delta"] == [{"id": "精度验收-params", "before": "partial",
                                        "after": "failed", "transition": "regressed"}]


def test_hard_output_budget_fails_before_dispatch_and_survives_freeze(local, tmp_path, monkeypatch):
    cli, access = local
    monkeypatch.setattr(CapabilityClient, "call", lambda *a, **kw: pytest.fail("unexpected HTTP request"))
    unsafe = ["--select", "item:工程验收2", "--service-access", access, "--max-output-tokens", "131073"]
    frozen = tmp_path / "estimated.json"
    soft = cli(0, "plan", *unsafe, "--out", frozen)
    assert soft["output_budget"]["default_cases"] == ["工程验收2-01"]
    strict = "--require-hard-output-budget"
    for command in (["plan", *unsafe], ["doctor", *unsafe], ["run", "--execute", *unsafe],
                    ["doctor", "--plan", frozen, "--service-access", access],
                    ["run", "--execute", "--plan", frozen, "--service-access", access]):
        error = cli(2, *command, strict)
        assert error["kind"] == "error" and error["endpoint_requests"] == 0
        assert error["error"]["code"] == "output_budget_unbounded"
    path = tmp_path / "strict.json"
    args = ["--service-access", access, "--select", "共享-validate-01", "--max-output-tokens", "1024"]
    normal = cli(0, "plan", *args)
    reviewed = cli(0, "plan", *args, strict, "--out", path)
    assert normal["units"] == reviewed["units"]
    assert reviewed["execution"]["require_hard_output_budget"]
    assert reviewed["plan_sha256"] != normal["plan_sha256"]
    doctor = cli(0, "doctor", "--plan", path, "--service-access", access)
    assert doctor["require_hard_output_budget"] and doctor["output_budget"]["default_tokens"] == 0
    assert cli(2, "doctor", "--plan", path, "--service-access", access, "--max-output-tokens", "1023")[
        "error"]["code"] == "output_budget_exceeded"
