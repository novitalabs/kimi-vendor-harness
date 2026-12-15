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
    view = cli(1, "report", "--gate", "e2e", "--run-dir", r["run_dir"])
    assert view["e2e"]["findings"][0]["category"] == "service"
    assert view["e2e"]["unexecuted"] == list(range(2, len(r["results"]) + 1))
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


def test_platform_and_deployment_cli_preserve_wire_and_block_unmeasured_acceptance(local, tmp_path, monkeypatch):
    import hashlib
    from novita_self_test.config import canonical_hash

    cli, access = local
    digest = "sha256:" + "a" * 64
    runtime = "fixture@" + digest
    service = json.loads(access.read_bytes())
    service.update(runtime_id=runtime, deployment_id="site/service/68", gateway="test")
    access.write_text(json.dumps(service))

    def success(self, request, **kwargs):
        payload = {"model": "fixture", "id": "sample", "object": "chat.completion", "created": 1,
                   "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
                   "choices": [{"index": 0, "message": {"role": "assistant", "content": "OK",
                                                      "reasoning_content": "example"}, "finish_reason": "stop"}]}
        raw = json.dumps(payload)
        reply = parse_reply(200, raw, stream=False, headers={"x-trace-id": "sample"})
        reply.raw_bytes_sha256 = hashlib.sha256(raw.encode()).hexdigest()
        return reply

    monkeypatch.setattr(CapabilityClient, "call", success)
    report = cli(0, "run", "--execute", "--select", "共享-validate-01", "--service-access", access)
    monkeypatch.setattr(CapabilityClient, "call", lambda *a, **kw: pytest.fail("unexpected traffic in review"))
    run = Path(report["run_dir"])
    info = ["--run-dir", run]
    original = (run / "report.json").read_bytes()
    client = json.loads((run / report["results"][0]["evidence"]).read_bytes())
    keys = {"trace_id": "sample", "request_sha256": client["request_sha256"],
            "upstream_completion_id": "up-test", "attempt": 1}

    def save(name, data):
        path = tmp_path / name
        path.write_text(json.dumps(data))
        return path

    raw = save("fusion.json", {"records": [{**keys, "upstream_status": 200, "client_status": 200,
                                            "input_tokens": 10, "output_tokens": 5,
                                            "inference_cluster_id": "site", "upstream_model": "fixture"}]})
    gw = tmp_path / "gateway.json"
    gateway = cli(0, "gateway", "import", *info, "--fusion", raw, "--out", gw)
    common = {"schema_version": 1, "source": "loopback", "cluster": "site", "runtime_id": runtime,
              "served_model": "fixture", "plan_sha256": report["plan_sha256"], "report_sha256": gateway["report_sha256"]}
    snapshot = {"observed_at": "2026-12-15T00:00:00Z", "manifest_version": 68, "image_tag": "fixture:a",
                "replicas": [{"role": "engine", "uid": "p1", "image_digest": digest}]}
    deployment = {**common, "kind": "deployment_evidence", "deployment_id": service["deployment_id"],
                  "expected_replicas": {"engine": 1}, "before": snapshot,
                  "after": {**snapshot, "observed_at": "2026-12-15T00:01:00Z"}}
    platform = {**common, "kind": "platform_evidence", "gateway_sha256": canonical_hash(gateway),
                "artifact_sha256": "a" * 64, "metering_models": {k: k for k in (
                    "text_chat", "image_chat", "text_claw", "image_claw")},
                "records": [{**keys, "usage": {"category": "text_chat", "model_id": "text_chat",
                                               "input_tokens": 10, "output_tokens": 5},
                             "otel": {"gateway_trace_id": "a" * 32, "server_trace_id": "a" * 32,
                                      "gateway_span_id": "b" * 16, "server_parent_span_id": "b" * 16,
                                      "server_span_id": "c" * 16}}]}
    args = ["report", *info, "--gateway-evidence", gw, "--deployment-evidence", save("dep.json", deployment),
            "--platform-evidence", save("platform.json", platform)]
    view = cli(0, *args)
    assert view["wire_status"] == "passed"
    assert view["evidence_sha256"]["gateway"] == canonical_hash(gateway)
    assert view["declared_target"]["runtime_id"] == runtime
    assert not {"base_url", "headers", "api_key_env"}.intersection(view["declared_target"])
    assert view["acceptance"]["diagnostic"]
    assert view["deployment"]["source_link"] == "unconfirmed"
    assert view["platform"]["items"]["工程验收6"]["coverage"] == "partial"
    for gate in ("engineering", "acceptance"):
        strict = cli(2, *args, "--gate", gate)
        assert strict["status"] == "incomplete" and strict["wire_status"] == "passed"
        assert {"工程验收5", "工程验收6", "工程验收44"} <= set(strict["acceptance"]["blockers"])
    save("dep.json", {**deployment, "after": {**deployment["after"], "manifest_version": 69}})
    assert cli(2, *args)["error"]["code"] == "run_evidence_invalid"
    assert (run / "report.json").read_bytes() == original


def test_e2e_exports_a_redacted_offline_reproduction(local, tmp_path, monkeypatch):
    cli, access = local

    def bad(self, request, **kwargs):
        return parse_reply(400, json.dumps({"error": {"type": "invalid_request_error",
            "param": "private-user-input", "message": "secret arbitrary body content"}}),
            stream=False, headers={"x-trace-id": "trace-demo", "x-other": "private-header"})

    monkeypatch.setattr(CapabilityClient, "call", bad)
    original = cli(1, "run", "--execute", "--select", "共享-validate-01", "--service-access", access)
    run = Path(original["run_dir"])
    digest = (run / "report.json").read_bytes()
    monkeypatch.setattr(CapabilityClient, "call", lambda *a, **kw: pytest.fail("offline review sent traffic"))
    folder = tmp_path / "pack"
    args = ["report", "--run-dir", run, "--gate", "e2e", "--failure-dir", folder]
    view = cli(1, *args)
    assert view["e2e"]["status"] == "failed" and view["endpoint_requests"] == 0
    assert view["e2e"]["findings"][0]["category"] == "behavior"
    row = folder / "000001"
    packet = json.loads((row / "request-identity.json").read_bytes())
    assert packet["trace_id"] == "trace-demo" and packet["case"] == "共享-validate-01"
    assert packet["receipt_sha256"] == original["results"][0]["evidence_sha256"]
    assert packet["producer"] == original["producer"] and packet["related_ordinals"] == [1]
    clauses = json.loads((row / "expected.json").read_bytes())["requirements"]
    assert any(c["document_source"] and c["revision"] and c["id"] == "工程验收11" for c in clauses)
    assert "200 → 400" in (folder / "summary.md").read_text()
    assert (folder.stat().st_mode & 0o077) == 0
    assert json.loads((row / "actual.json").read_bytes())["http_status"] == 400
    assert json.loads((row / "expected.json").read_bytes())["http_statuses"] == [200]
    assert "kimi-harness plan" in (row / "reproduction.md").read_text()
    assert (folder / "summary.md").is_file()
    text = "".join(p.read_text() for p in folder.rglob("*") if p.is_file())
    for private in ("secret arbitrary", "private-user-input", "private-header", "OFFLINE_HARNESS_TEST", "--execute"):
        assert private not in text
    assert cli(2, *args)["kind"] == "error"
    assert (run / "report.json").read_bytes() == digest


@pytest.mark.parametrize("case,exit_code,expected", [
    ("工程验收58-01", 2, "observed"),
    ("工程验收1-01", 1, "failed"),
])
def test_e2e_preserves_observation_only_and_disputed_contracts(case, exit_code, expected, local, monkeypatch):
    cli, access = local

    def success(self, request, **kwargs):
        response = {"model": "fixture", "id": "example", "object": "chat.completion", "created": 1,
                    "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
                    "choices": [{"index": 0, "message": {"role": "assistant", "content": "OK",
                                 "reasoning_content": "example"}, "finish_reason": "stop"}]}
        return parse_reply(200, json.dumps(response), stream=False)

    monkeypatch.setattr(CapabilityClient, "call", success)
    original = cli(exit_code, "run", "--execute", "--select", case, "--service-access", access)
    result = cli(exit_code, "report", "--gate", "e2e", "--run-dir", original["run_dir"])
    assert result["status"] == expected
    if expected == "observed":
        assert result["e2e"]["observations"] == [1, 2]
        assert result["e2e"]["findings"] == []
    else:
        assert [f["category"] for f in result["e2e"]["findings"]] == [
            "source_conflict", "source_conflict", "behavior"]
