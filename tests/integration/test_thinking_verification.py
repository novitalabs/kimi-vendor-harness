"""Replay the real CLI artifacts, on a synthetic HTTP fixture bound exclusively to loopback."""
from __future__ import annotations

import copy
import hashlib
import importlib.util
import io
import json
import secrets
import shutil
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from novita_self_test import capability_runtime
from novita_self_test.cli import main
from novita_self_test.config import ServiceAccess, canonical_hash
from novita_self_test.execution_plan import create_plan
from novita_self_test.model_contract import load_profile

ROOT = Path(__file__).resolve().parents[2]


def synthetic_observation(req, trace):
    # A deliberately simple test double. No registry, plan or oracle is read by the server.
    control = req.get("thinking", {})
    enabled = control.get("type", "enabled") == "enabled"
    effort = control.get("effort", req.get("reasoning_effort", "max"))
    keep = {"present": False} if control.get("keep") == "interleaved" else {"present": True, "value": "all"}
    return {"request_sha256": canonical_hash(req), "trace_id": trace, "n": 1,
            "rendered_channel": "think" if enabled else "response", "rendered_effort": effort if enabled else None,
            "normalized_keep": keep, "temperature": 1.0 if enabled else 0.6000000238418579,
            "top_p": 0.949999988079071, "frequency_penalty": 0, "presence_penalty": 0}


@pytest.fixture(scope="module")
def archived(tmp_path_factory):
    directory = tmp_path_factory.mktemp("thinking")
    spec = importlib.util.spec_from_file_location("loopback", ROOT / "examples/contract-loopback.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    records = []

    class Handler(module.Handler):
        def do_POST(self):
            raw = self.rfile.read(int(self.headers["Content-Length"]))
            self.rfile = io.BytesIO(raw)
            self.trace = secrets.token_hex(16)
            records.append(synthetic_observation(json.loads(raw), self.trace))
            super().do_POST()

        def _send(self, status, body, content_type, headers):
            super()._send(status, body, content_type, {**headers, "X-Trace-Id": self.trace})

    with pytest.MonkeyPatch.context() as env, ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        env.setenv("NVST_RESULTS_ROOT", str(directory))
        env.setenv("NVST_TOKEN_PARAM", "max_tokens")
        env.setenv("NVST_THINKING_TEST", secrets.token_hex(24))
        env.setenv("NO_PROXY", "127.0.0.1,localhost")
        for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
            env.delenv(key, raising=False)
        service = ServiceAccess.from_dict({"model_family": "kimi-k31-pro", "base_url": f"http://127.0.0.1:{server.server_port}/v1",
            "served_model": "fixture", "api_key_env": "NVST_THINKING_TEST", "headers": {},
            "think_mode": "kimi", "runtime_id": "synthetic-test"})
        items = load_profile(service.model_family)["contract"]["thinking_items"]
        assert items == [f"工程验收{i}" for i in (0, 1, 3, 10, 11, 12, 25, 38, 58, 59)]
        plan = create_plan(model=service.model_family, selectors=["item:" + i for i in items], service=service, max_requests=48)
        assert (len(plan["cases"]), plan["request_budget"], plan["max_output_tokens_budget"]) == (26, 39, 32967)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            report = capability_runtime.run_plan(plan, service, max_requests=48, allow_opt_in=True)
        finally:
            server.shutdown()
            thread.join(timeout=2)
    assert len(records) == plan["request_budget"] == report["actual_requests"]
    assert report["status"] == "observed" and report["gate_summary"]["items"]["status"] == "incomplete"
    capture = {"schema_version": 1, "plan_sha256": plan["plan_sha256"], "kind": "thinking_observations",
               "runtime_id": "synthetic-test", "source": "loopback", "trace_header": "x-trace-id", "observations": records}
    return Path(report["run_dir"]), capture


@pytest.fixture
def replay(archived, tmp_path, monkeypatch, capsys):
    folder, capture = archived
    run = tmp_path / "copy"
    shutil.copytree(folder, run)
    monkeypatch.setenv("NO_PROXY", "different-since-run")
    monkeypatch.setenv("NVST_TOKEN_PARAM", "max_completion_tokens")
    monkeypatch.setattr(ServiceAccess, "credential", lambda *a: pytest.fail("offline verification requested credentials"))
    monkeypatch.setattr(capability_runtime.CapabilityClient, "call", lambda *a, **kw: pytest.fail("sent HTTP"))

    def invoke(data=None, *, code):
        args = ["items", "verify-thinking", "--run-dir", str(run)]
        if data is not None:
            path = tmp_path / "measurements.json"
            path.write_text(json.dumps(data))
            args += ["--observations", str(path)]
        actual = main(args)
        result = json.loads(capsys.readouterr().out)
        assert actual == code, result.get("error") or result.get("status")
        assert result["endpoint_requests"] == 0
        return result

    return invoke, run, copy.deepcopy(capture)


def by_item(result):
    return {row["id"]: row for row in result["items"]}


def test_wire_and_model_evidence_stay_distinct(replay):
    invoke, run, data = replay
    before = (run / "report.json").read_bytes()
    wire = by_item(invoke(code=2))
    assert {i for i, row in wire.items() if row["status"] == "incomplete"} == {f"工程验收{i}" for i in (1, 10, 11, 58, 59)}
    data["observations"].reverse()
    combined = invoke(data, code=0)
    assert combined["status"] == combined["mandatory_status"] == "passed"
    assert combined["source"] == "loopback"
    assert all(i["status"] == "passed" for i in combined["items"])
    assert by_item(combined)["工程验收58"]["wire_verdict"] == "partial"
    assert (run / "report.json").read_bytes() == before


def test_incomplete_and_failed_facts_are_distinct(replay):
    invoke, _, data = replay
    rows = by_item(invoke(code=2))
    by_trace = {e["trace_id"]: e for e in data["observations"]}

    def find(n, name, step=0):
        check = next(c for c in rows[f"工程验收{n}"]["checks"] if c["case"] == name and c["step"] == step)
        return by_trace[check["trace_id"]]

    # The same wire answers can conceal different downstream bugs.
    find(58, "工程验收58-01")["rendered_effort"] = "high"
    del find(59, "工程验收59-02")["normalized_keep"]
    find(11, "共享-validate-01")["top_p"] = .8
    result = by_item(invoke(data, code=1))
    assert result["工程验收1"]["status"] == "passed"
    assert result["工程验收11"]["status"] == result["工程验收58"]["status"] == "failed"
    assert result["工程验收59"]["status"] == "incomplete"
    assert any(c["mismatches"] == ["rendered_effort"] for c in result["工程验收58"]["checks"])
    find(59, "工程验收59-01")["normalized_keep"] = {"present": True, "value": None}
    assert by_item(invoke(data, code=1))["工程验收59"]["status"] == "failed"


def test_absent_whole_object_keep_is_distinct_from_unknown(replay):
    invoke, run, data = replay
    receipt = json.loads(next(run.glob("共享-validate-01-*.json")).read_text())
    trace = receipt["response"]["headers"]["x-trace-id"]
    record = next(r for r in data["observations"] if r["trace_id"] == trace)
    del record["normalized_keep"]
    assert by_item(invoke(data, code=2))["工程验收59"]["status"] == "incomplete"
    record["normalized_keep"] = {"present": False}
    rows = by_item(invoke(data, code=1))
    assert rows["工程验收59"]["status"] == "failed"
    assert rows["工程验收10"]["status"] == "passed"


def test_one_missing_stream_cannot_borrow_nonstream_measurement(replay):
    invoke, run, data = replay
    receipt = json.loads(next(run.glob("共享-sample-06-*-stream-*.json")).read_text())
    trace = receipt["response"]["headers"]["x-trace-id"]
    data["observations"] = [r for r in data["observations"] if r["trace_id"] != trace]
    result = by_item(invoke(data, code=2))
    for number in (10, 58):
        row = result[f"工程验收{number}"]
        assert row["status"] == "incomplete"
        assert {c["mode"]: c["status"] for c in row["checks"] if c["case"] == "共享-sample-06"} == {
            "stream": "incomplete", "nonstream": "passed"}


@pytest.mark.parametrize("fault", ["runtime", "plan", "other-run", "duplicate", "wrong-body",
                                    "tamper", "path", "count", "order", "reused-trace", "claim-only",
                                    "rehash-bad-answer", "missing-digest"])
def test_cannot_use_unbound_or_corrupt_evidence(replay, fault):
    invoke, run, data = replay
    records = data["observations"]
    if fault == "runtime":
        data["runtime_id"] = "other"
    elif fault == "plan":
        data["plan_sha256"] = "0" * 64
    elif fault == "other-run":
        records[0]["trace_id"] = "unrelated"
    elif fault == "duplicate":
        records.append(records[0])
    elif fault == "wrong-body":
        records[0]["request_sha256"] = "f" * 64
    elif fault == "tamper":
        p = next(run.glob("共享-validate-01-*.json"))
        value = json.loads(p.read_text())
        value["response"]["raw"] = "{}"
        p.write_text(json.dumps(value))
    elif fault == "path":
        p = run / "report.json"
        value = json.loads(p.read_text())
        value["results"][0]["evidence"] = "../unexpected.json"
        p.write_text(json.dumps(value))
    elif fault in {"count", "order"}:
        p = run / "report.json"
        value = json.loads(p.read_text())
        if fault == "count":
            value["actual_requests"] = 0
        else:
            value["results"].reverse()
        p.write_text(json.dumps(value))
    elif fault in {"reused-trace", "rehash-bad-answer", "missing-digest"}:
        p = next(run.glob("共享-validate-01-*.json"))
        value = json.loads(p.read_text())
        if fault == "reused-trace":
            value["response"]["headers"]["x-trace-id"] = records[0]["trace_id"]
        elif fault == "rehash-bad-answer":
            value["response"]["raw"] = "{}"
            value["response"]["raw_bytes_sha256"] = hashlib.sha256(b"{}").hexdigest()
        p.write_text(json.dumps(value))
        report = json.loads((run / "report.json").read_text())
        row = next(r for r in report["results"] if r["evidence"] == p.name)
        if fault == "missing-digest":
            del row["evidence_sha256"]
        else:
            row["evidence_sha256"] = hashlib.sha256(p.read_bytes()).hexdigest()
        (run / "report.json").write_text(json.dumps(report))
    elif fault == "claim-only":
        data["source"] = "parser_kwargs"
    assert invoke(data, code=2)["error"]["code"] == "thinking_evidence_invalid"


def test_offline_gateway_projection_matches_reordered_attempts_and_preserves_wire(replay, tmp_path, capsys):
    from novita_self_test.gateway import correlate
    from novita_self_test.config import ConfigError
    from novita_self_test.saved_run import read_run

    invoke, run, _ = replay
    saved = read_run(run)
    original = (run / "report.json").read_bytes()
    focus = invoke(code=2)
    (tmp_path / "thinking.json").write_text(json.dumps(focus))
    records = []
    for receipt in saved.receipts:
        trace = receipt.headers["x-trace-id"]
        row = {"ordinal": receipt.ordinal, "trace_id": trace, "client_status": receipt.status,
               "upstream_status": receipt.status, "attempt": 1, "inference_cluster_id": "fixture",
               "input_tokens": receipt.usage.get("prompt_tokens"), "extra": "not-for-export"}
        if receipt.ordinal == 1:
            records.append({**row, "client_status": None, "upstream_status": 503})
            row["attempt"] = 2
        if receipt.ordinal == 2:
            row.update(attempt=0, upstream_status=None)
            row.pop("inference_cluster_id")
        records.append(row)
    raw, normalized = tmp_path / "raw.json", tmp_path / "gateway.json"
    raw.write_text(json.dumps({"records": records[::-1],
                               "error_rewrites": [{"trace_id": records[1]["trace_id"], "original": "private text"}]}))
    args = ["gateway", "import", "--run-dir", str(run), "--fusion", str(raw), "--out", str(normalized)]
    assert main(args) == 0
    data = json.loads(capsys.readouterr().out)
    assert data == json.loads(normalized.read_bytes())
    assert data["endpoint_requests"] == 0 and "private text" not in normalized.read_text()
    assert "not-for-export" not in normalized.read_text()
    assert [r["attempt"] for r in data["records"][:3]] == [1, 2, 0]
    view = ["report", "--run-dir", str(run), "--gateway-evidence", str(normalized),
            "--thinking-verification", str(tmp_path / "thinking.json"), "--expect-cluster", "fixture"]
    assert main(view) == 2
    reviewed = json.loads(capsys.readouterr().out)
    assert reviewed["kind"] == "run_review" and reviewed["endpoint_requests"] == 0
    assert reviewed["wire_status"] == "observed" and reviewed["status"] == "incomplete"
    assert reviewed["thinking"]["missing_requests"] == 28
    assert [len(reviewed["summary"][k]["mandatory"]) for k in ("requested", "touched", "registry")] == [10, 14, 55]
    gw = reviewed["gateway"]
    assert (gw["matched"], gw["upstream_traces"], gw["upstream_attempts"]) == (39, 38, 39)
    assert gw["requests"][0]["error_rewritten"]
    assert main(view + ["--format", "markdown"]) == 2
    assert "Upstream traces 38" in capsys.readouterr().out
    assert main(args) == 2  # An existing output cannot be silently replaced.
    assert json.loads(capsys.readouterr().out)["kind"] == "error"
    assert (run / "report.json").read_bytes() == original

    for mutate in (
        lambda d: d.update(report_sha256="0"*64),
        lambda d: d.update(plan_sha256="0"*64),
        lambda d: d["records"].append(d["records"][0]),
        lambda d: d["records"][0].update(attempt=4),
        lambda d: d["records"][0].update(trace_id="unrelated"),
        lambda d: d["records"][0].update(request_sha256="0"*64),
        lambda d: d["records"][0].update(cluster="unexpected"),
        lambda d: d["records"][0].pop("cluster"),
        lambda d: d["records"][0].update(client_status=200),
        lambda d: d["records"][1].update(client_status=412),
        lambda d: d["records"][1].update(input_tokens=999999),
        lambda d: d["records"][2].update(upstream_status=400),
        lambda d: d["records"][0].update(raw_body="forbidden"),
    ):
        forged = copy.deepcopy(data)
        mutate(forged)
        with pytest.raises(ConfigError):
            correlate(saved, forged, expected_cluster="fixture")
    data["records"].pop()
    data["status"] = "incomplete"
    assert correlate(saved, data)["missing"] == [39]


def test_saved_run_rejects_removed_receipt_and_wrong_join(replay, tmp_path, capsys):
    _, run, _ = replay
    raw = tmp_path / "gateway.json"
    raw.write_text('{"records":[{"trace_id":"foreign","attempt":0}]}')
    assert main(["gateway", "import", "--run-dir", str(run), "--fusion", str(raw)]) == 2
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "run_evidence_invalid"
    p = run / "report.json"
    report = json.loads(p.read_bytes())
    report["results"].pop()
    p.write_text(json.dumps(report))
    assert main(["report", "--run-dir", str(run)]) == 2
    error = json.loads(capsys.readouterr().out)
    assert error["endpoint_requests"] == 0 and error["error"]["code"] == "run_evidence_invalid"


@pytest.fixture(scope="module")
def linked_archive(archived, tmp_path_factory):
    from novita_self_test.engine_evidence import import_engine
    from novita_self_test.gateway import import_fusion
    from novita_self_test.saved_run import read_run

    root = tmp_path_factory.mktemp("engine-link")
    directory, synthetic = archived
    saved = read_run(directory)
    gateway, capture = root / "gateway.json", root / "capture.json"
    events = []
    for r in saved.receipts:
        trace = r.headers["x-trace-id"]
        events.extend([
            {"trace_id": trace, "attempt": 1, "upstream_request_id": f"retry-{r.ordinal}",
             "upstream_status": 503, "client_status": None, "inference_cluster_id": "here"},
            {"trace_id": trace, "attempt": 2, "upstream_completion_id": f"done-{r.ordinal}",
             "upstream_request_id": f"final-{r.ordinal}", "upstream_model": "served-kimi-k3",
             "upstream_status": r.status, "client_status": r.status, "inference_cluster_id": "here",
             "upstream_request_sha256": canonical_hash({"upstream": r.ordinal})}])
    fusion = root / "fusion.json"
    fusion.write_text(json.dumps({"records": events[::-1]}))
    gateway.write_text(json.dumps(import_fusion(saved, fusion, "x-trace-id")))
    gaps = import_engine(saved, gateway, None)
    assert gaps["status"] == "incomplete" and gaps["matched"] == 0
    assert gaps["required"] == 28 and gaps["missing_fields"] == 57
    by_trace = {r["trace_id"]: r for r in synthetic["observations"]}
    records = []
    for row in gaps["records"]:
        n = row["ordinal"]
        actual = by_trace[row["trace_id"]]
        records.append({"upstream_completion_id": f"done-{n}", "attempt": 2, "model": "served-kimi-k3",
                        "engine_request_id": f"engine-{n}", "ingress_sha256": canonical_hash({"upstream": n}),
                        "observed": {k: actual[k] for k in row["required_fields"]}})
    data = {"schema_version": 1, "kind": "engine_capture", "source": "loopback", "runtime_id": "synthetic-test",
            "revision": "b" * 40, "plan_sha256": saved.plan["plan_sha256"], "report_sha256": saved.report_sha256,
            "records": records[::-1]}
    capture.write_text(json.dumps(data))
    return saved, gateway, capture


def test_linked_model_measurements_flow_through_cli(replay, linked_archive, tmp_path, capsys):
    _, run, _ = replay
    _, gw, capture = linked_archive
    def cli(code, *args):
        rc = main([str(a) for a in args])
        result = json.loads(capsys.readouterr().out)
        assert rc == code, result.get("error") or result.get("status")
        assert result["endpoint_requests"] == 0
        return result

    args = ["--run-dir", run, "--gateway-evidence", gw]
    before = (run / "report.json").read_bytes()
    gap = cli(2, "engine", "import", *args)
    assert gap["missing_fields"] == 57
    inp = tmp_path / "joined.json"
    data = cli(0, "engine", "import", *args, "--capture", capture, "--expect-cluster", "here", "--out", inp)
    assert data["matched"] == 28 and data["status"] == "ready" and not data["revision_pinned"]
    args += ["--engine-evidence", inp]
    result = cli(0, "items", "verify-thinking", *args)
    assert result["source"] == "loopback" and result["status"] == "passed"
    focused = tmp_path / "thinking.json"
    focused.write_text(json.dumps(result))
    review = cli(2, "report", *args, "--thinking-verification", focused)
    assert review["engine"]["matched"] == 28 and review["wire_status"] == "observed"
    assert (run / "report.json").read_bytes() == before
    assert cli(2, "report", "--run-dir", run, "--thinking-verification", focused)["kind"] == "error"
    data["records"][0]["attempt"] = 9
    inp.write_text(json.dumps(data))
    assert cli(2, "report", *args)["kind"] == "error"


def test_engine_rejects_ambiguous_or_untrusted_exports(linked_archive, tmp_path):
    from novita_self_test.config import ConfigError
    from novita_self_test.engine_evidence import import_engine

    saved, gw, origin = linked_archive
    source = json.loads(origin.read_bytes())
    path = tmp_path / "capture.json"
    for override in ({"source": "source_replay"}, {"runtime_id": "other"},
                     {"plan_sha256": "1"*64}, {"report_sha256": "1"*64},
                     {"records": [source["records"][0]] * 2}):
        path.write_text(json.dumps({**source, **override}))
        with pytest.raises(ConfigError):
            import_engine(saved, gw, path)
    for change in ({"model": "other"}, {"attempt": 1}, {"attempt": 0}, {"attempt": 2.0},
                   {"ingress_sha256": "2"*64}, {"request_sha256": "2"*64},
                   {"trace_id": "missing"}, {"upstream_request_id": "retry-1"},
                   {"upstream_completion_id": "done-unknown"}, {"observed": {"n": True}},
                   {"observed": {"messages": ["not for export"]}}, {"prompt_text": "private"}):
        event = {**source["records"][0], **change}
        path.write_text(json.dumps({**source, "records": [event]}))
        with pytest.raises(ConfigError):
            import_engine(saved, gw, path)
    with pytest.raises(ConfigError):
        import_engine(saved, gw, origin, "different-cluster")


def test_engine_mismatch_and_unknown_fields_never_promote_a_wire_result(linked_archive, archived, tmp_path):
    from novita_self_test.engine_evidence import import_engine
    from novita_self_test.thinking_verification import verify_thinking

    saved, gw, origin = linked_archive
    path, result = tmp_path / "capture.json", tmp_path / "bound.json"
    for missing in (True, False):
        capture = json.loads(origin.read_bytes())
        choice = next(e for e in capture["records"] if "n" in e["observed"])
        if missing:
            del choice["observed"]["n"]
        else:
            choice["observed"]["n"] = 2
        path.write_text(json.dumps(capture))
        evidence = import_engine(saved, gw, path)
        assert evidence["missing_fields"] == int(missing)
        result.write_text(json.dumps(evidence))
        verified = verify_thinking(archived[0], gateway=gw, engine=result)
        assert by_item(verified)["工程验收11"]["status"] == ("incomplete" if missing else "failed")


def write_json(path, data):
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


@pytest.mark.parametrize("section", ["status", "gate", "items", "counts", "summary"])
def test_review_recomputes_recorded_rollups(replay, section, capsys):
    _, run, _ = replay
    path = run / "report.json"
    report = json.loads(path.read_bytes())
    gate = report["gate_summary"]
    if section == "status":
        report["status"] = "passed"
    elif section == "gate":
        gate["status"] = "failed"
    elif section == "items":
        gate["items"]["status"] = "passed"
    elif section == "counts":
        gate["result_counts"]["failed"] = 3
    else:
        report["summary"]["retest"]["failed"] = ["invented"]
    write_json(path, report)
    assert main(["report", "--run-dir", str(run)]) == 2
    output = json.loads(capsys.readouterr().out)
    assert output["error"]["code"] == "run_evidence_invalid"
    if section in {"status", "counts"}:
        for args in (["compare", "--baseline", str(path), "--candidate", str(path)],
                     ["plan", "--failed-from", str(path), "--repeat", "1"]):
            assert main(args) == 2
            assert json.loads(capsys.readouterr().out)["error"]["code"] == "run_evidence_invalid"


def test_standalone_thinking_cannot_change_a_wire_review(replay, tmp_path, capsys):
    invoke, run, capture = replay
    wire = invoke(code=2)
    focus = tmp_path / "focus.json"
    args = ["report", "--run-dir", str(run), "--thinking-verification", str(focus)]
    by_item(wire)["工程验收1"]["status"] = "passed"
    write_json(focus, wire)
    assert main(args) == 2
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "run_evidence_invalid"

    measured = invoke(capture, code=0)
    write_json(focus, measured)
    assert main(args) == 2
    reference = json.loads(capsys.readouterr().out)
    assert reference["thinking"]["verification"] == "reference_only"
    assert reference["status"] == "observed"
    args += ["--observations", str(tmp_path / "measurements.json")]
    assert main(args) == 2
    assert json.loads(capsys.readouterr().out)["thinking"]["verification"] == "recomputed"
    by_item(measured)["工程验收1"]["status"] = "failed"
    write_json(focus, measured)
    assert main(args[:-2]) == 2
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "run_evidence_invalid"
    assert main(args) == 2
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "run_evidence_invalid"


@pytest.mark.parametrize("remove_trace", [True, False])
def test_missing_trace_keeps_all_required_measurements(replay, linked_archive, tmp_path, remove_trace):
    from novita_self_test.engine_evidence import import_engine
    from novita_self_test.run_review import review
    from novita_self_test.saved_run import read_run
    from novita_self_test.thinking_verification import verify_thinking

    _, run, _ = replay
    _, gw, origin = linked_archive
    report = json.loads((run / "report.json").read_bytes())
    index, result = next((i, r) for i, r in enumerate(report["results"]) if r["id"] == "共享-validate-01")
    path = run / result["evidence"]
    receipt = json.loads(path.read_bytes())
    trace = receipt["response"]["headers"]["x-trace-id"]
    if remove_trace:
        del receipt["response"]["headers"]["x-trace-id"]
        write_json(path, receipt)
        result["evidence_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
        write_json(run / "report.json", report)
    saved = read_run(run)
    gateway = json.loads(gw.read_bytes())
    gateway.update(report_sha256=saved.report_sha256, status="incomplete",
                   records=[r for r in gateway["records"] if r["trace_id"] != trace])
    gw = write_json(tmp_path / "gw.json", gateway)
    data = json.loads(origin.read_bytes())
    data.update(report_sha256=saved.report_sha256,
                records=[r for r in data["records"] if r["engine_request_id"] != f"engine-{index + 1}"])
    evidence = import_engine(saved, gw, write_json(tmp_path / "partial.json", data))
    assert (evidence["required"], evidence["matched"], evidence["missing_fields"]) == (28, 27, 8)
    assert evidence["status"] == "incomplete"
    missing = next(r for r in evidence["records"] if r["ordinal"] == index + 1)
    assert missing["missing_reason"] == ("trace_id_missing" if remove_trace else "gateway_event_missing")
    assert missing["trace_id"] == (None if remove_trace else trace)
    engine = write_json(tmp_path / "engine.json", evidence)
    checked = verify_thinking(run, gateway=gw, engine=engine)
    view = review(saved, gw, write_json(tmp_path / "checked.json", checked), engine=engine)
    assert view["status"] == "incomplete"
    assert view["thinking"]["missing_fields"] == 8
    assert view["thinking"]["missing_requests"] == 1


def test_retest_rebuilds_review_and_catches_input_only_failure(replay, linked_archive, tmp_path, capsys):
    from novita_self_test.engine_evidence import import_engine

    _, run, _ = replay
    saved, gw, source = linked_archive
    data = json.loads(source.read_bytes())
    default = next(e for e in data["records"] if "n" in e["observed"])["observed"]
    default["normalized_keep"] = {"present": False}
    del default["top_p"]
    engine = write_json(tmp_path / "joined.json", import_engine(saved, gw, write_json(tmp_path / "c.json", data)))
    inputs = ["--run-dir", str(run), "--gateway-evidence", str(gw), "--engine-evidence", str(engine)]
    path = tmp_path / "review.json"
    handoff = tmp_path / "measured"
    assert main(["report", *inputs, "--out", str(path), "--failure-dir", str(handoff)]) == 1
    view = json.loads(capsys.readouterr().out)
    measurement, = json.loads((handoff / "index.json").read_bytes())["ordinals"]
    packet = json.loads((handoff / f"{measurement:06d}" / "actual.json").read_bytes())
    assert packet["category"] == "model_input" and packet["status"] == "passed"
    assert {f for m in packet["measurement_mismatches"] for f in m["fields"]} == {"normalized_keep"}
    assessment = view["acceptance"]
    assert view["wire_status"] == "observed" and assessment["diagnostic"]
    assert assessment["engineering_status"] == "incomplete"
    assert assessment["model_input_status"] == "diagnostic"
    assert assessment["retest"]["wire_cases"] == []
    assert assessment["retest"]["model_input_cases"] == ["共享-validate-01"]
    assert assessment["retest"]["collect_evidence"] == ["共享-validate-01"]
    assert assessment["measurements"]["reasons"] == {"engine_field_missing": 1}
    assert assessment["measurements"]["missing_fields"] == 1
    assert main(["report", *inputs, "--gate", "engineering"]) == 2
    assert json.loads(capsys.readouterr().out)["status"] == "incomplete"
    args = ["plan", "--retest-from-review", str(path), *inputs, "--repeat", "1"]
    assert main(args) == 0
    plan = json.loads(capsys.readouterr().out)
    assert not plan["executable"] and plan["retest"]["diagnostic"]
    assert plan["retest"]["case_ids"] == ["共享-validate-01"]
    assert plan["retest"]["review_sha256"] == canonical_hash(view)
    assert plan["request_budget"] == 1 and plan["max_output_tokens_budget"] == 1024
    view["acceptance"]["retest"]["model_input_cases"] = ["工程验收58-01"]
    write_json(path, view)
    assert main(args) == 2
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "run_evidence_invalid"


def test_review_retest_lists_missing_without_scheduling_more_traffic(replay, linked_archive, tmp_path, capsys):
    from novita_self_test.engine_evidence import import_engine

    _, run, _ = replay
    saved, gw, _ = linked_archive
    engine = write_json(tmp_path / "missing.json", import_engine(saved, gw, None))
    files = ["--run-dir", str(run), "--gateway-evidence", str(gw), "--engine-evidence", str(engine)]
    path = tmp_path / "view.json"
    assert main(["report", *files, "--out", str(path)]) == 2
    assessment = json.loads(capsys.readouterr().out)["acceptance"]
    assert assessment["retest"]["collect_evidence"] and not assessment["retest"]["model_input_cases"]
    assert main(["plan", *files, "--retest-from-review", str(path), "--repeat", "1"]) == 2
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "retest_empty"


def test_synthetic_pd_routes_preserve_final_attempt_and_reject_ambiguous_rewrites(linked_archive, tmp_path):
    from novita_self_test.config import ConfigError
    from novita_self_test.engine_evidence import import_engine

    saved, gateway, origin = linked_archive
    capture = json.loads(origin.read_bytes())
    event = next(r for r in capture["records"] if "n" in r["observed"])
    decode = {"attempt": 1, "status": 200, "runtime_id": capture["runtime_id"], "pod_uid": "decode",
              "external_id": event["upstream_completion_id"], "engine_request_id": event["engine_request_id"],
              "sent_sha256": "d" * 64, "received_sha256": "d" * 64}
    prefill = {**decode, "pod_uid": "prefill", "engine_request_id": "p-1",
               "sent_sha256": "b" * 64, "received_sha256": "b" * 64}
    route = {"mode": "skip_prefill", "proxy_ingress_sha256": event["ingress_sha256"], "decode": decode, "prefill": []}
    event.update(ingress_sha256=decode["received_sha256"], routing=route)

    def check(data):
        return import_engine(saved, gateway, write_json(tmp_path / "pd.json", data))

    assert check(capture)["status"] == "ready"
    route["mode"] = "pd"
    route["prefill"] = [{**prefill, "status": 503},
                        {**prefill, "attempt": 2, "engine_request_id": "p-2", "observed": copy.deepcopy(event["observed"])}]
    complete = check(capture)
    assert complete["matched"] == complete["required"] == 28
    assert complete["missing_fields"] == 0
    for mutate in (
        lambda d: d.update(mode="skip_prefill"),
        lambda d: d.update(prefill=[]),
        lambda d: d.update(proxy_ingress_sha256="a" * 64),
        lambda d: d["prefill"][0].update(status=200),
        lambda d: d["prefill"][1].update(attempt=3),
        lambda d: d["prefill"][1].update(status=503),
        lambda d: d["prefill"][1].update(runtime_id="other"),
        lambda d: d["prefill"][1].update(received_sha256="a" * 64),
        lambda d: d["prefill"][1]["observed"].update(rendered_channel="response"),
        lambda d: d["decode"].update(external_id="other"),
        lambda d: d["decode"].update(engine_request_id="other"),
        lambda d: d["decode"].update(sent_sha256="f" * 64),
    ):
        changed = copy.deepcopy(capture)
        mutate(next(e["routing"] for e in changed["records"] if "routing" in e))
        with pytest.raises(ConfigError):
            check(changed)
    with pytest.raises(ConfigError):
        check({**capture, "source": "model_input"})
    del event["routing"]
    with pytest.raises(ConfigError):
        check(capture)  # Direct joins still require identical body digests.


def test_wire_review_anticipates_obligations_before_engine_export(replay, capsys):
    _, run, _ = replay
    assert main(["report", "--run-dir", str(run)]) == 2
    view = json.loads(capsys.readouterr().out)
    assert view["wire_status"] == "observed"
    summary = view["acceptance"]["measurements"]
    assert summary["required_requests"] == summary["missing_requests"] == 28
    assert summary["required_fields"] == summary["missing_fields"] == 57
    assert summary["reasons"] == {"engine_evidence_not_supplied": 28}
    assert summary["by_field"]["normalized_keep"] == 7
    assert "共享-validate-01" in view["acceptance"]["retest"]["collect_evidence"]


def test_retest_rejects_same_counts_with_different_upstream_ids(replay, linked_archive, tmp_path, capsys):
    _, run, _ = replay
    _, gateway, _ = linked_archive
    before = tmp_path / "review.json"
    assert main(["report", "--run-dir", str(run), "--gateway-evidence", str(gateway), "--out", str(before)]) == 2
    assert json.loads(capsys.readouterr().out)["kind"] == "run_review"
    other = json.loads(gateway.read_bytes())
    other["records"][0]["upstream_request_id"] = "different-id"
    alternate = write_json(tmp_path / "other-gateway.json", other)
    assert main(["plan", "--run-dir", str(run), "--gateway-evidence", str(alternate),
                 "--retest-from-review", str(before), "--repeat", "1"]) == 2
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "run_evidence_invalid"


def test_e2e_decides_assertions_without_promoting_observations_or_needing_engine_data(
        replay, linked_archive, tmp_path, capsys):
    from novita_self_test.engine_evidence import import_engine

    _, run, _ = replay
    saved, gw, original = linked_archive
    source = run / "report.json"
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    args = ["report", "--run-dir", str(run), "--gate", "e2e"]
    assert main(args) == 0
    review = json.loads(capsys.readouterr().out)
    assert review["status"] == review["acceptance"]["e2e_status"] == "passed"
    assert review["wire_status"] == "observed"
    assert review["acceptance"]["engineering_status"] == "incomplete"
    assert review["acceptance"]["measurements"]["missing_fields"] == 57
    assert review["e2e"]["counts"] == {"passed": 37, "observed": 2}
    assert len(review["e2e"]["observations"]) == 2
    assert review["e2e"]["items"]["工程验收59"] == "passed"
    assert review["e2e"]["items"]["工程验收58"] == "observed"
    assert "工程验收44" in review["e2e"]["uncovered"]
    assert review["e2e"]["findings"] == []

    capture = json.loads(original.read_bytes())
    next(r for r in capture["records"] if "n" in r["observed"])["observed"]["n"] = 2
    engine = write_json(tmp_path / "measured.json", import_engine(
        saved, gw, write_json(tmp_path / "different.json", capture)))
    files = ["--gateway-evidence", str(gw), "--engine-evidence", str(engine)]
    handoff = tmp_path / "wire"
    path = tmp_path / "wire.json"
    assert main(args + files + ["--failure-dir", str(handoff), "--out", str(path)]) == 0
    measured = json.loads(capsys.readouterr().out)
    assert measured["thinking"]["statuses"]["工程验收11"] == "failed"
    assert measured["e2e"] == review["e2e"]
    assert measured["acceptance"]["engineering_status"] == "incomplete"
    assert not json.loads((handoff / "index.json").read_bytes())["ordinals"]
    assert main(["plan", "--retest-from-review", str(path), "--run-dir", str(run), *files, "--repeat", "1"]) == 2
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "retest_empty"
    assert hashlib.sha256(source.read_bytes()).hexdigest() == digest


def test_e2e_log_projection_uses_final_full_id_and_keeps_pd_legs_separate(
        replay, linked_archive, tmp_path, capsys):
    _, run, _ = replay
    saved, gw, _ = linked_archive
    target = json.loads(gw.read_bytes())
    for row in target["records"]:
        if "upstream_completion_id" in row:
            row["upstream_completion_id"] = "chatcmpl-" + row["upstream_completion_id"]
    path = write_json(tmp_path / "fusion.json", target)
    epp = write_json(tmp_path / "epp.json", {"rows": [{
        "id": "done-1", "ordinal": 1,
        "events": [{"action": "EPP received request"},
                   {"action": "EPP sent request body response(s) to proxy", "target": "served-kimi-k3"},
                   {"action": "EPP sent response body back to proxy"}],
    }]})
    log = tmp_path / "server.jsonl"
    args = ["report", "--gate", "e2e", "--run-dir", str(run), "--gateway-evidence", str(path),
            "--epp-evidence", str(epp), "--rust-logs", str(log)]

    def line(role, request, engine):
        return json.dumps({"role": role, "pod_uid": role + "-1", "cluster": "here",
                           "message": "chat completion finished", "private": "discard-me",
                           "fields": {"request_id": request, "model": "served-kimi-k3",
                                      "engine_request_id": engine, "output": "discard-me"}})

    lines = [line("decode", "retry-1", "wrong-engine"),
             line("prefill", "chatcmpl-done-1", "p-1"), line("prefill", "chatcmpl-done-1", "p-2"),
             line("decode", "chatcmpl-done-1", "d-1"), line("decode", "chatcmpl-done-10-extra", "wrong-engine")]
    log.write_text("\n".join(lines))
    assert main(args) == 0
    view = json.loads(capsys.readouterr().out)
    first = view["gateway"]["requests"][0]
    assert first["epp_observed"] and first["epp_request_id"] == "done-1"
    assert first["final"]["attempt"] == 2 and first["prior_attempts"][0]["attempt"] == 1
    assert view["gateway"]["trace_header"] == "x-trace-id"
    assert first["rust"]["status"] == "matched"
    assert [e["engine_request_id"] for e in first["rust"]["legs"]] == ["p-1", "p-2", "d-1"]
    assert view["request_logs"]["epp_matched"] == view["request_logs"]["rust"]["matched"] == 1
    assert "discard-me" not in json.dumps(view) and "wrong-engine" not in json.dumps(view)
    assert view["acceptance"]["measurements"]["missing_fields"] == 57
    log.write_text("\n".join([*lines, lines[3]]))
    assert main(args) == 0
    changed = json.loads(capsys.readouterr().out)
    assert changed["gateway"]["requests"][0]["rust"]["status"] == "ambiguous"
    assert view["evidence_sha256"]["rust_logs"] != changed["evidence_sha256"]["rust_logs"]
    other = json.loads(epp.read_bytes())
    other["rows"][0]["ordinal"] = 2
    write_json(epp, other)
    assert main(args) == 2
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "run_evidence_invalid"
