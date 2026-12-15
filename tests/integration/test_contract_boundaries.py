"""Exercise two vendors, two releases and two engines without shipping a fictional product."""
from __future__ import annotations

import copy
import hashlib
import json
import os
import shlex
import shutil
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
import yaml

from novita_self_test.capability_runtime import run_plan
from novita_self_test.case_catalog import lint_cases, load_cases
from novita_self_test.config import ConfigError, ServiceAccess, canonical_hash
from novita_self_test.contracts import validate_contract
from novita_self_test.execution_plan import create_plan, load_plan, verify_plan
from novita_self_test.model_contract import identity
from novita_self_test.report_comparison import compare, load_report
from novita_self_test.requirements import validate_report
from novita_self_test.suite import run_suite

ROOT = Path(__file__).resolve().parents[2]
KIMI = "kimi-k31-pro"
OTHER = "fixture-chat-r1"


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False))


def install(root, model=OTHER, release="r1", vendor="fixture"):
    """Scope identical local ids to the contract, sharing one reviewed input file."""
    source = "sources/fixture.yaml"
    files = ["eval/fixture/sample/cases.jsonl"]
    write(root / source, {"sources": {"fixture": {"kind": "synthetic_test"}}})
    profile = {
        "schema_version": 1, "model_id": model, "family": "fixture-chat", "status": "ready",
        "contract": {"vendor": vendor, "release": release, "revision": "v1", "case_files": files,
                     "provenance": source, "components": {}, "suites": []},
        "features": {f: {"expectation": "required", "evidence": [source+"#fixture"]} for f in ("protocol", "streaming")},
        "efforts": {}, "notes": [],
        "authority": {"checkpoint": None, "encoder": None, "tokenizer": None,
                      "api_contract": source+"#fixture", "stream_protocol": "openai-chat-v1",
                      "thinking_dialect": "none", "unknowns": []}}
    write(root / "profiles" / f"{model}.yaml", profile)
    directory = root / "sources/requirements" / model
    write(directory / "index.yaml", {"model": model, "primary": "v1", "documents": ["v1"]})
    write(directory / "v1/items.yaml", {
        "schema_version": 1, "model": model, "document": {"source": "fixture", "revision": "v1", "title": "Fixture"},
        "items": [{"id": "text.reply", "requirement": "Return a public answer", "source": "1",
                   "group": "feature", "mandatory": True, "entry": "wire", "coverage": "wired",
                   "stage": "sample", "witnesses": ["plain.echo"]}]})
    case = {"id": "plain.echo", "title": "Echo text", "capability": "protocol", "stage": "sample",
            "role": "gate", "determinism": "contract", "tags": ["smoke"],
            "source": {"id": "fixture", "path": source+"#fixture", "adaptation": "Local-only smoke"},
            "knowledge": ["knowledge/fixture.md"], "likely_components": ["api"],
            "modes": ["nonstream", "stream"], "max_output_tokens": 9,
            "steps": [{"request": {"messages": [{"role": "user", "content": "echo"}]},
                       "expect": {"status": 200, "public_turn": True, "finish_reason": "stop"}}]}
    path = root / files[0]
    path.parent.mkdir(parents=True, exist_ok=True)
    (root / "knowledge/fixture.md").write_text("Synthetic fixture")
    path.write_text(json.dumps(case) + "\n")
    return path


@pytest.fixture
def checkout(tmp_path, monkeypatch):
    for name in ("src", "schemas", "eval", "knowledge", "profiles", "sources"):
        shutil.copytree(ROOT / name, tmp_path / name, ignore=shutil.ignore_patterns("__pycache__"))
    for name in ("pyproject.toml", "uv.lock"):
        shutil.copyfile(ROOT / name, tmp_path / name)
    monkeypatch.setenv("NVST_RESULTS_ROOT", str(tmp_path / "outputs"))
    monkeypatch.setenv("SYNTHETIC_API_ENV", "synthetic-contract-test")
    monkeypatch.setenv("NO_PROXY", "localhost,127.0.0.1")
    install(tmp_path)
    return tmp_path


def target(model=OTHER, *, engine="synthetic-a", port=9, **overrides):
    return ServiceAccess.from_dict({
        "model_family": model, "base_url": f"http://127.0.0.1:{port}/v1",
        "api_key_env": "SYNTHETIC_API_ENV", "headers": {}, "served_model": "route-alias",
        "engine": engine, "engine_version": "build-1", "gateway": "loopback",
        **overrides})


def test_catalog_and_registry_belong_to_selected_contract(checkout):
    plan = create_plan(model=OTHER, selectors=["item:text.reply"], root=checkout)
    assert plan["contract"]["vendor"] == "fixture"
    assert plan["contract"]["release"] == "r1"
    assert plan["contract"]["protocol"] == "openai-chat-v1"
    assert len(plan["cases"]) == 1 and plan["request_budget"] == 2
    assert [r["id"] for r in plan["items"]] == ["text.reply"]
    assert set(plan["inputs"]) >= {"sources/fixture.yaml", "eval/fixture/sample/cases.jsonl"}
    assert not any("kimi" in p for p in plan["inputs"])
    assert len(load_cases(checkout, model=KIMI)) == 145
    assert validate_report(OTHER, root=checkout)["unmapped_cases"] == []
    assert validate_report(KIMI, root=checkout)["status"] == "passed"
    assert lint_cases(model=OTHER, root=checkout)["status"] == "passed"
    with pytest.raises(ConfigError):
        lint_cases(model=OTHER, files=["eval/validate/cases.jsonl"], root=checkout)


def test_unrelated_catalog_corruption_cannot_break_selected_contract(checkout):
    (checkout / "eval/validate/cases.jsonl").write_text("{bad json")
    (checkout / "sources/provenance.yaml").write_text("not yaml: [")
    plan = create_plan(model=OTHER, root=checkout, service=target())
    assert len(verify_plan(plan, target(), root=checkout)) == 2
    with pytest.raises(ConfigError):
        create_plan(model=KIMI, root=checkout)


def test_contract_and_runtime_are_independent_identities(checkout):
    second = "fixture-chat-r2"
    install(checkout, second, "r2")
    a = create_plan(model=OTHER, root=checkout, service=target())
    b = create_plan(model=OTHER, root=checkout, service=target(engine="synthetic-b"))
    other = create_plan(model=second, root=checkout, service=target(second))
    assert a["contract"] == b["contract"] and a["units"] == b["units"]
    assert a["plan_sha256"] != b["plan_sha256"]
    assert a["contract"]["sha256"] != other["contract"]["sha256"]
    with pytest.raises(ConfigError, match="target"):
        verify_plan(a, target(engine="synthetic-b"), root=checkout)
    for u in verify_plan(a, target(), root=checkout):
        assert not {"thinking", "reasoning_effort", "chat_template_kwargs"} & u.request.keys()
        assert u.request["model"] == "route-alias"


def test_vendor_environment_is_scoped_to_its_protocol(checkout, monkeypatch):
    monkeypatch.delenv("NVST_TOKEN_PARAM", raising=False)
    monkeypatch.setenv("KVV_TOKEN_PARAM", "max_completion_tokens")
    other = create_plan(model=OTHER, service=target(), root=checkout)
    assert other["execution"]["token_parameter"] == "max_tokens"
    assert all("max_tokens" in u.request for u in verify_plan(other, target(), root=checkout))
    kimi = target(KIMI, think_mode="kimi")
    original = create_plan(model=KIMI, service=kimi, selectors=["共享-sample-02"], root=checkout)
    assert "max_completion_tokens" in verify_plan(original, kimi, root=checkout)[0].request


def test_unsupported_vendor_checks_fail_before_execution(checkout):
    path = checkout / "eval/fixture/sample/cases.jsonl"
    original = json.loads(path.read_text())
    for extra in ({"thinking": True, "effort": "high"}, {"expect": {"status": 200, "no_marker_leak": True}},
                  {"request": {"messages": [{"role": "user", "content": "x"}], "thinking": {"type": "disabled"}}}):
        case = {**original, "steps": [{**original["steps"][0], **extra}]}
        path.write_text(json.dumps(case))
        with pytest.raises(ConfigError) as exc:
            create_plan(model=OTHER, service=target(), root=checkout)
        assert exc.value.code == "case_invalid"


def test_real_loopback_reports_do_not_join_across_contracts(checkout):
    seen = []
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append((self.path, req))
            shared = {"id": "synthetic", "model": "route-alias", "created": 1}
            if req["stream"]:
                events = [({"role": "assistant"}, None), ({"content": "echo"}, None), ({}, "stop")]
                chunks = [{**shared, "object": "chat.completion.chunk",
                           "choices": [{"index": 0, "finish_reason": why, "delta": delta}]} for delta, why in events]
                text = "".join("data: "+json.dumps(c)+"\n\n" for c in chunks)+"data: [DONE]\n\n"
            else:
                text = json.dumps({**shared, "object": "chat.completion",
                    "choices": [{"index": 0, "message": {"role": "assistant", "content": "echo"}, "finish_reason": "stop"}]})
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream" if req["stream"] else "application/json")
            self.end_headers()
            self.wfile.write(text.encode())

    second = "fixture-chat-r2"
    install(checkout, second, "r2")
    reports = []
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            for model, engine in [(OTHER, "one"), (OTHER, "two"), (second, "two")]:
                service = target(model, engine=engine, port=server.server_port)
                plan = create_plan(model=model, service=service, root=checkout, max_requests=2)
                reports.append(run_plan(plan, service, max_requests=2, root=checkout))
        finally:
            server.shutdown()
            thread.join(timeout=2)
    assert len(seen) == 6 and all(path == "/v1/chat/completions" for path, _ in seen)
    assert all("thinking" not in req and "reasoning_effort" not in req for _, req in seen)
    assert all(r["status"] == "passed" and r["items"][0]["verdict"] == "passed" for r in reports)
    assert all(r["contract"]["vendor"] == "fixture" for r in reports)
    same = compare(reports[0], reports[1])
    assert same["changes"][0]["transition"] == "unchanged"
    assert same["target_delta"]["baseline_target"]["engine"] == "one"
    assert same["target_delta"]["candidate_target"]["engine"] == "two"
    cross = compare(reports[1], reports[2])
    assert cross["status"] == "incomplete" and cross["target_delta"]["comparable"] is False
    assert cross["changes"][0]["transition"] == "not_comparable"
    assert cross["item_delta"] == []
    validate_contract(cross, "comparison.schema.json")
    assert all(report["schema_version"] == 1 for report in reports)
    legacy = copy.deepcopy(reports[0])
    del legacy["contract"]
    legacy["schema_version"] = 4
    old = checkout / "old-report.json"
    old.write_text(json.dumps(legacy))
    assert compare(load_report(old), reports[0])["status"] == "incomplete"
    assert compare(load_report(old), legacy)["status"] == "passed"
    old_bound = {**reports[0], "schema_version": 5}
    old.write_text(json.dumps(old_bound))
    assert load_report(old) == old_bound
    assert compare(load_report(old), old_bound)["status"] == "passed"
    assert compare(load_report(old), reports[0])["status"] == "incomplete"
    for malformed in ({**legacy, "schema_version": 1}, {**legacy, "schema_version": 5},
                      {**old_bound, "schema_version": 4}, {**old_bound, "schema_version": 99}):
        old.write_text(json.dumps(malformed))
        with pytest.raises(ConfigError) as exc:
            load_report(old)
        assert exc.value.code == "report_invalid"


def cli(root, *args, exit_code=0):
    command = [sys.executable, "-m", "novita_self_test", *map(str, args)]
    result = subprocess.run(command, capture_output=True, text=True, timeout=60, cwd=root,
                            env={**os.environ, "PYTHONPATH": str(root / "src")})
    assert result.returncode == exit_code, result.stdout[-600:] + result.stderr[-300:]
    return json.loads(result.stdout)


def test_model_aware_cli_without_network(checkout):
    path = checkout / "access.json"
    path.write_text(json.dumps(target().public_dict()))
    selection = cli(checkout, "contracts")
    assert {row["contract"]["vendor"] for row in selection["contracts"]} == {"moonshot", "fixture"}
    assert selection["endpoint_requests"] == 0
    plan = cli(checkout, "plan", "--service-access", path, "--select", "all")
    assert plan["model"] == OTHER and plan["request_budget"] == 2 and plan["contract"] == identity(OTHER, checkout)
    assert cli(checkout, "doctor", "--service-access", path)["planned_requests"] == 2
    assert cli(checkout, "lint", "--model", OTHER)["model"] == OTHER
    assert cli(checkout, "items", "validate", "--model", OTHER)["status"] == "passed"
    assert cli(checkout, "suite", "list", "--model", OTHER)["suites"] == []
    assert cli(checkout, "component", "list", "--model", OTHER)["boundaries"] == []
    for action in (["parser", "validate"], ["component", "validate", "--boundary", "thinking"]):
        denied = cli(checkout, *action, "--model", OTHER, exit_code=2)
        assert denied["error"]["code"] == "component_boundary_unknown" and denied["endpoint_requests"] == 0
    denied = cli(checkout, "plan", "--model", KIMI, "--service-access", path, exit_code=2)
    assert denied["error"]["code"] == "model_mismatch" and denied["endpoint_requests"] == 0
    denied = cli(checkout, "suite", "run", "--suite", "params", "--checkout", checkout,
                 "--service-access", path, exit_code=2)
    assert denied["error"]["code"] == "official_suite_unknown"


def test_different_engine_adapters_share_only_the_selected_golden(checkout):
    profile_path = checkout / "profiles" / f"{OTHER}.yaml"
    profile = yaml.safe_load(profile_path.read_text())
    profile["contract"]["components"] = {"normalize": "components/fixture/normalize.jsonl"}
    write(profile_path, profile)
    path = checkout / "components/fixture/normalize.jsonl"
    path.parent.mkdir(parents=True)
    messages = [{"role": "user", "content": "one message"}]
    path.write_text(json.dumps({"id": "fixture-only", "request": {"messages": messages}, "expect": {"messages": messages}}))
    entries = cli(checkout, "component", "list", "--model", OTHER)["boundaries"]
    assert len(entries) == 1 and f"--model {OTHER}" in entries[0]["command"]
    # A normalized list and an engine that stores role/text pairs can be
    # projected to the same contract without sharing their representation.
    for engine, code in [
        ("direct", 'messages = x["request"]["messages"]'),
        ("tuples", 'pairs = [(m["role"], m["content"]) for m in x["request"]["messages"]]\n'
                   '    messages = [dict(role=r, content=c) for r,c in pairs]'),
        ("broken", 'messages = []'),
    ]:
        bridge = checkout / f"{engine}.py"
        bridge.write_text('import json, sys\nfor line in sys.stdin:\n    x = json.loads(line)\n'
                          '    assert set(x) == {"id", "request"}\n    ' + code +
                          '\n    print(json.dumps({"id":x["id"],"messages":messages}))\n')
        out = cli(checkout, "component", "run", "--model", OTHER, "--boundary", "normalize",
                  "--adapter", shlex.join([sys.executable, str(bridge)]), exit_code=int(engine == "broken"))
        assert out["model"] == OTHER and out["endpoint_requests"] == 0 and out["vector_count"] == 1
        assert out["contract"] == identity(OTHER, checkout)
        assert out["vectors_sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
        assert out["results"][0]["status"] == ("failed" if engine == "broken" else "passed")


def test_changed_requirement_revision_is_not_a_fix(checkout):
    original = create_plan(model=OTHER, service=target(), root=checkout)
    file = checkout / "sources/requirements" / OTHER / "v1/items.yaml"
    doc = yaml.safe_load(file.read_text())
    doc["items"][0]["requirement"] = "A revised obligation"
    write(file, doc)
    revised = create_plan(model=OTHER, service=target(), root=checkout)
    assert original["contract"]["sha256"] != revised["contract"]["sha256"]
    with pytest.raises(ConfigError) as exc:
        verify_plan(original, target(), root=checkout)
    assert exc.value.code == "plan_drift"
    def report(plan, status):
        return {"model": OTHER, "contract": plan["contract"], "run_dir": "fixture", "scenario_sha256": {"plain.echo": "a"*64},
                "items": [{"id": "text.reply", "verdict": status}],
                "results": [{"id": "plain.echo", "step": 0, "repeat": 0, "group": 0, "mode": "stream", "status": status}]}
    changed = compare(report(original, "failed"), report(revised, "passed"))
    assert changed["status"] == "incomplete" and not changed["item_delta"]
    assert changed["changes"][0]["transition"] == "not_comparable"


def test_unmatched_suite_reports_stop_before_http(checkout, monkeypatch):
    from novita_self_test.capability_runtime import CapabilityClient
    monkeypatch.setattr(CapabilityClient, "call", lambda *a, **k: pytest.fail("unexpected HTTP"))
    service = target(KIMI, think_mode="kimi")
    plan = create_plan(model=KIMI, service=service, selectors=["共享-validate-01"], root=checkout)
    kvv = checkout / "fixture-kvv"
    (kvv / "tests/params").mkdir(parents=True)
    preview = run_suite("params", checkout=kvv, service=service)
    assert preview["contract"] == plan["contract"]
    assert preview["service_sha256"] == canonical_hash(service.public_dict())
    for reports in [[{**preview, "service_sha256": "0"*64}], [{**preview, "contract": identity(OTHER, checkout)}],
                    [preview, preview], [{k:v for k,v in preview.items() if k != "contract"}]]:
        with pytest.raises(ConfigError) as exc:
            run_plan(plan, service, max_requests=1, root=checkout, suite_reports=reports)
        assert exc.value.code == "official_suite_report_invalid"


def test_unknown_protocol_and_cross_registry_witness_stop_before_selection(checkout):
    file = checkout / "sources/requirements" / OTHER / "v1/items.yaml"
    document = yaml.safe_load(file.read_text())
    document["items"][0]["witnesses"].append("共享-sample-01")
    write(file, document)
    with pytest.raises(ConfigError) as exc:
        create_plan(model=OTHER, service=target(), root=checkout)
    assert exc.value.code == "requirements_invalid"
    profile_path = checkout / "profiles" / f"{OTHER}.yaml"
    profile = yaml.safe_load(profile_path.read_text())
    for protocol in ("unregistered-protocol", "kimi-stream-k31"):
        profile["authority"]["stream_protocol"] = protocol
        write(profile_path, profile)
        with pytest.raises(ConfigError) as invalid:
            create_plan(model=OTHER, service=target(), root=checkout)
        assert invalid.value.code == "profile_invalid"


def test_a_second_kimi_revision_can_reuse_the_catalog_with_independent_rules(checkout):
    # Test-only migration rehearsal. No second Moonshot profile is distributed.
    key = "fixture-kimi-review"
    profile = yaml.safe_load((checkout / "profiles/kimi-k31-pro.yaml").read_text())
    profile["model_id"] = key
    profile["contract"].update(release="synthetic-next", revision="test-only")
    profile["efforts"]["high"]["expectation"] = "unknown"
    write(checkout / "profiles" / f"{key}.yaml", profile)
    root = checkout / "sources/requirements"
    shutil.copytree(root / KIMI, root / key)
    for path in (root / key).rglob("*.yaml"):
        doc = yaml.safe_load(path.read_text())
        doc["model"] = key
        write(path, doc)
    original = create_plan(model=KIMI, selectors=["共享-sample-07"], service=target(KIMI, think_mode="kimi"), root=checkout)
    different = create_plan(model=key, selectors=["共享-sample-07"], service=target(key, think_mode="kimi"), root=checkout)
    assert original["request_budget"] == 2 and original["executable"]
    assert original["contract"]["vendor"] == different["contract"]["vendor"] == "moonshot"
    assert original["contract"]["sha256"] != different["contract"]["sha256"]
    assert different["request_budget"] == 0 and not different["executable"]
    assert different["cases"][0]["missing_requirements"] == ["effort:high:unknown"]


@pytest.mark.parametrize("version", [5, 6])
def test_legacy_plans_remain_readable_without_execution(checkout, version):
    plan = create_plan(model=OTHER, service=target(), root=checkout)
    del plan["plan_sha256"]
    if version == 5:
        del plan["contract"]
    plan["schema_version"] = version
    plan["plan_sha256"] = canonical_hash(plan)
    old = checkout / "archive.json"
    old.write_text(json.dumps(plan))
    assert load_plan(old) == plan
    with pytest.raises(ConfigError):
        validate_contract(plan, "plan.schema.json")
    with pytest.raises(ConfigError) as exc:
        verify_plan(plan, target(), root=checkout)
    assert exc.value.code == "plan_drift"
    invalid = dict(plan, schema_version=6 if version == 5 else 5)
    old.write_text(json.dumps(invalid))
    with pytest.raises(ConfigError) as exc:
        load_plan(old)
    assert exc.value.code == "plan_invalid"


def test_protocol_specific_assets_and_dialects_fail_closed(checkout):
    with pytest.raises(ConfigError) as exc:
        create_plan(model=OTHER, service=target(think_mode="kimi"), root=checkout)
    assert exc.value.code == "thinking_dialect_mismatch"
    path = checkout / "profiles" / f"{OTHER}.yaml"
    base = yaml.safe_load(path.read_text())
    for change in ({"case_files": ["eval/../eval/validate/cases.jsonl"]}, {"suites": ["params"]},
                   {"components": {"thinking": "components/thinking/vectors.jsonl"}}):
        profile = copy.deepcopy(base)
        profile["contract"].update(change)
        write(path, profile)
        with pytest.raises(ConfigError) as bad:
            create_plan(model=OTHER, root=checkout, service=target())
        assert bad.value.code == "profile_invalid"
