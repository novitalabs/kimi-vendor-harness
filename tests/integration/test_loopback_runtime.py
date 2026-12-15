"""Real HTTP negative controls, bound exclusively to 127.0.0.1 (no model).

All keys and responses here are synthetic. HTTP traffic is counted by the
server as well as the runner so records cannot be mistaken for requests.
"""
from __future__ import annotations

import copy
import importlib.util
import json
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from novita_self_test import capability_runtime as runtime
from novita_self_test.case_catalog import build_plan, load_cases, select_cases
from novita_self_test.cli import main
from novita_self_test.config import ConfigError, ServiceAccess
from novita_self_test.execution_plan import create_plan

ROOT = Path(__file__).resolve().parents[2]


def completion(content: Any = "OK", *, calls=None, finish=None, usage=None):
    message = {"role": "assistant", "content": content}
    if calls is not None:
        message["tool_calls"] = calls
    return {"id": "chatcmpl-test", "model": "fake", "object": "chat.completion", "created": 0,
            "choices": [{"index": 0, "message": message,
                         "finish_reason": finish or ("tool_calls" if calls else "stop")}],
            "usage": usage or {"prompt_tokens": 2, "completion_tokens": 3, "total_tokens": 5}}


def call(name="get_weather", arguments='{"city":"Beijing"}', id="call_0"):
    return {"id": id, "type": "function", "function": {"name": name, "arguments": arguments}}


def frames():
    return [
        {"choices": [{"index": 0, "delta": {"role": "assistant", "content": ""}, "finish_reason": None}]},
        {"choices": [{"index": 0, "delta": {"tool_calls": [{"index": 0, **call(arguments="")}]}, "finish_reason": None}]},
        {"choices": [{"index": 0, "delta": {"tool_calls": [{"index": 0, "function": {"arguments": '{"city":"Beijing"}'}}]}, "finish_reason": None}]},
        {"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]},
        {"choices": [], "usage": {"prompt_tokens": 2, "completion_tokens": 3, "total_tokens": 5}},
    ]


def sse(chunks, done=True):
    return "".join("data: " + json.dumps({"id": "chatcmpl-test", "model": "fake", "object": "chat.completion.chunk", "created": 0, **chunk}) + "\n\n" for chunk in chunks) + ("data: [DONE]\n\n" if done else "")


def send(handler, status=200, body=None, *, raw=None, stream=False):
    data = (raw if raw is not None else json.dumps(body)).encode()
    handler.send_response(status)
    handler.send_header("Content-Type", "text/event-stream" if stream else "application/json")
    handler.send_header("Content-Length", str(len(data)))
    handler.end_headers()
    handler.wfile.write(data)
    handler.wfile.flush()


@pytest.fixture
def endpoint(monkeypatch, tmp_path):
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("LOOPBACK_TEST_KEY", "synthetic-loopback-secret")
    monkeypatch.setenv("NVST_RESULTS_ROOT", str(tmp_path / "runs"))

    @contextmanager
    def serve(responder=None, base_handler: type[BaseHTTPRequestHandler] = BaseHTTPRequestHandler):
        requests = []

        class Handler(base_handler):
            def log_message(self, format, *args):
                pass

            def do_POST(self):
                request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                requests.append(request)
                if responder is None:
                    # Rewind-free reuse of the healthy fixture's request handler.
                    import io
                    self.rfile = io.BytesIO(json.dumps(request).encode())
                    self.headers.replace_header("Content-Length", str(len(self.rfile.getvalue())))
                    do_post = getattr(base_handler, "do_POST", None)
                    assert callable(do_post)
                    return do_post(self)
                responder(self, request, len(requests))

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        access = ServiceAccess.from_dict({"model_family": "kimi-k31-pro", "base_url": f"http://127.0.0.1:{server.server_port}/v1",
            "served_model": "fake", "api_key_env": "LOOPBACK_TEST_KEY", "headers": {}, "think_mode": "opensource"})
        try:
            yield access, requests
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)
    return serve


def catalog_plan(*selectors, repeat=1):
    return build_plan(select_cases(load_cases(ROOT), list(selectors)), model="kimi-k31-pro", repeat=repeat, root=ROOT)


def evidence(report, n=0):
    return json.loads(Path(report["run_dir"], report["results"][n]["evidence"]).read_text())


def thinking_handler(*faults):
    spec = importlib.util.spec_from_file_location("contract_loopback", ROOT / "examples/contract-loopback.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert set(faults) <= module.FAULTS.keys()
    module.Handler.faults = set(faults)
    return module.Handler


def test_thinking_http_pass_does_not_certify_control_precedence(endpoint):
    selectors = [f"item:工程验收{i}" for i in (0, 1, 3, 10, 11, 12, 58, 59)]
    with endpoint(base_handler=thinking_handler()) as (access, requests):
        access = ServiceAccess.from_dict({**access.public_dict(), "think_mode": "kimi"})
        plan = create_plan(model=access.model_family, selectors=selectors, service=access, max_requests=40)
        report = runtime.run_plan(plan, access, max_requests=40)
    assert report["planned_requests"] == report["actual_requests"] == len(requests)
    assert report["status"] == "observed"
    assert report["gate_summary"]["status"] == "passed"
    assert report["gate_summary"]["items"]["status"] == "incomplete"
    verdicts = {i["id"]: i["verdict"] for i in report["items"]}
    assert all(verdicts[f"工程验收{i}"] == "partial" for i in (1, 10, 11, 58, 59))
    assert verdicts["工程验收12"] == verdicts["工程验收3"] == "passed"
    assert {r["id"] for r in report["results"] if r["status"] == "observed"} == {"工程验收58-01"}


@pytest.mark.parametrize("fault,case_id,code", [
    ("no_keep", "工程验收59-03", "prompt_delta_mismatch"),
    ("bad_recall", "共享-render-01", "content_numbers_mismatch"),
    ("extra_prefix", "工程验收3-01", "prompt_tokens_mismatch"),
    ("hidden_reasoning", "共享-sample-08", "reasoning_disabled_ineffective"),
    ("wrong_temperature_status", "工程验收1-01", "http_status_mismatch"),
])
def test_thinking_negative_controls(endpoint, fault, case_id, code):
    with endpoint(base_handler=thinking_handler(fault)) as (access, requests):
        access = ServiceAccess.from_dict({**access.public_dict(), "think_mode": "kimi"})
        plan = create_plan(model=access.model_family, service=access, max_requests=12,
                           selectors=[case_id, "item:工程验收3", "item:工程验收12", "item:工程验收59"])
        report = runtime.run_plan(plan, access, max_requests=12)
    assert report["actual_requests"] == len(requests)
    assert report["status"] == "failed"
    failures = [row for row in report["results"] if row["status"] == "failed"]
    expected = {case_id, "共享-render-01"} if fault == "no_keep" else {case_id}
    assert set(report["gate_summary"]["failures"]) == expected
    assert code in {p["code"] for r in failures if r["id"] == case_id for p in r["problems"]}
    verdicts = {i["id"]: i["verdict"] for i in report["items"]}
    assert verdicts["工程验收3"] == ("failed" if fault == "extra_prefix" else "passed")
    assert verdicts["工程验收12"] == ("failed" if fault in {"bad_recall", "no_keep"} else "passed")
    assert verdicts["工程验收59"] == ("failed" if fault == "no_keep" else "partial")
    if fault == "hidden_reasoning":
        assert {r["mode"] for r in failures} == {"stream", "nonstream"}


def test_healthy_smoke_through_cli_counts_exact_http_requests(endpoint, tmp_path, capsys):
    spec = importlib.util.spec_from_file_location("loopback_fake", ROOT / "tests/support/fake_k3_server.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    with endpoint(base_handler=module.Handler) as (access, requests):
        path = tmp_path / "access.json"
        path.write_text(json.dumps(access.public_dict()))
        for args in (["doctor", "--service-access", str(path)], ["plan", "--select", "smoke", "--format", "summary"],
                     ["plan", "--select", "smoke"], ["parser", "validate"]):
            assert main(args) == 0
            capsys.readouterr()
        assert not requests
        for old in (["list"], ["capabilities", "plan"], ["capabilities", "run", "--execute"]):
            assert main(old) == 2
            assert json.loads(capsys.readouterr().out)["error"]["code"] == "arguments_invalid"
        assert not requests
        args = ["run", "--service-access", str(path), "--select", "smoke", "--execute"]
        assert main(args + ["--max-requests", "12"]) == 2
        assert json.loads(capsys.readouterr().out)["error"]["code"] == "request_budget_exceeded"
        assert not requests
        assert main(args + ["--max-requests", "13"]) == 0
        report = json.loads(capsys.readouterr().out)
        assert len(requests) == report["actual_requests"] == report["planned_requests"] == 13
        assert len(report["results"]) == 13
        assert report["status"] == "passed"
        for row in report["results"]:
            assert Path(report["run_dir"], row["evidence"]).is_file()


@pytest.mark.parametrize("status,code,want", [
    (401, "unauthorized", "service_invalid"), (403, "forbidden", "service_invalid"),
    (402, "insufficient_quota", "service_invalid"), (429, "rate_limit", "execution_invalid"),
    (500, "server_error", "execution_invalid"), (503, "overloaded", "execution_invalid"),
])
def test_http_service_fail_fast_and_no_retry(endpoint, status, code, want):
    with endpoint(lambda h, req, n: send(h, status, {"error": {"code": code, "message": code}})) as (access, requests):
        report = runtime.run_plan(catalog_plan("smoke"), access, max_requests=13)
        assert len(requests) == report["actual_requests"] == 1
        assert report["status"] == want
        assert all(row["status"] == "not_run" for row in report["results"][1:])
        assert evidence(report)["response"]["status"] == status


def test_expected_400_but_500_is_robustness_failure_and_stops(endpoint):
    with endpoint(lambda h, req, n: send(h, 500, {"error": {"message": "grammar crashed"}})) as (access, requests):
        plan = catalog_plan("工程验收30-01", "工程验收56-02")
        report = runtime.run_plan(plan, access, max_requests=3)
        assert report["status"] == "failed"
        assert len(requests) == 1
        assert report["stop_reason"] == "service_unavailable"


def test_http_malformed_200_keeps_raw_evidence(endpoint):
    body = completion([])
    with endpoint(lambda h, req, n: send(h, body=body)) as (access, requests):
        report = runtime.run_plan(catalog_plan("工程验收57-01"), access, max_requests=1)
        assert report["status"] == "failed"
        assert len(requests) == 1
        assert json.loads(evidence(report)["response"]["raw"]) == body
        assert any(item["code"] == "response_invalid" for item in report["results"][0]["problems"])


@pytest.mark.parametrize("fault", ["healthy", "missing_id", "missing_name", "id_rewrite", "after_finish", "duplicate_usage", "missing_done", "after_done"])
def test_http_stream_lifecycle(endpoint, fault):
    chunks = frames()
    if fault == "missing_id":
        del chunks[1]["choices"][0]["delta"]["tool_calls"][0]["id"]
    elif fault == "missing_name":
        del chunks[1]["choices"][0]["delta"]["tool_calls"][0]["function"]["name"]
    elif fault == "id_rewrite":
        chunks[2]["choices"][0]["delta"]["tool_calls"][0]["id"] = "changed"
    elif fault == "after_finish":
        chunks.insert(-1, {"choices": [{"index": 0, "delta": {"content": "late"}, "finish_reason": None}]})
    elif fault == "duplicate_usage":
        chunks.append(copy.deepcopy(chunks[-1]))
    raw = sse(chunks, done=fault != "missing_done")
    if fault == "after_done":
        raw += sse([chunks[-1]], done=False)
    with endpoint(lambda h, req, n: send(h, raw=raw, stream=True)) as (access, requests):
        report = runtime.run_plan(catalog_plan("共享-assemble-05"), access, max_requests=1)
        want = "passed" if fault == "healthy" else "incomplete" if fault == "missing_done" else "failed"
        assert report["status"] == want
        assert len(requests) == 1
        assert evidence(report)["response"]["raw"] == raw


@pytest.mark.parametrize(("shape", "finish_reason", "done", "exit_status", "wire_codes", "argument_code"), [
    ("invalid_json", "tool_calls", False, 1, {"stream_done_missing"}, "arguments_json_invalid"),
    ("buffered", "tool_calls", False, 1, {"stream_done_missing"}, "stream_tool_arguments_buffered"),
    ("padding", "tool_calls", True, 1, set(), "stream_tool_arguments_buffered"),
    ("padding", "tool_calls", False, 1, {"stream_done_missing"}, "stream_tool_arguments_buffered"),
    ("short_padded", "tool_calls", True, 2, set(), "stream_scenario_unobserved"),
    ("short_padded", "tool_calls", False, 2, {"stream_done_missing"}, None),
    ("short_padded_split", "tool_calls", True, 2, set(), "stream_scenario_unobserved"),
    ("short_padded_split", "tool_calls", False, 2, {"stream_done_missing"}, None),
    ("split", "tool_calls", False, 2, {"stream_done_missing"}, None),
    ("split", "tool_calls", True, 0, set(), None),
    ("unfinished", None, False, 2, {"stream_finish_count_invalid", "stream_done_missing"}, None),
])
def test_tool_arguments_at_sse_eof(endpoint, tmp_path, capsys, shape, finish_reason, done, exit_status, wire_codes, argument_code):
    opening, tool_header, fragment, finish, _ = frames()
    tool_header["choices"][0]["delta"]["tool_calls"][0]["function"]["name"] = "draft_label"
    arguments = json.dumps({"label": "A tiled mosaic catches the morning light. " * 15})
    if shape in {"invalid_json", "unfinished"}:
        arguments = arguments[:-2]
    payload_length = None
    if shape in {"short_padded", "short_padded_split"}:
        compact = json.dumps({"label": "copper leaf"}, separators=(",", ":"))
        payload_length = len(compact)
        floor = catalog_plan("工程验收49-01")["cases"][0]["steps"][0]["expect"]["stream_checks"]["tool_argument_streaming"]
        pad_length = floor - payload_length
        padding = (" \t\r\n" * pad_length)[:pad_length]
        key, value = compact.split(":", 1)
        parts = (key + ":" + padding, value)  # Interior formatting; trimming cannot remove it.
        if shape == "short_padded":
            parts = ("".join(parts),)
        assert len("".join(parts)) == floor
    elif shape in {"split", "invalid_json"}:
        parts = (arguments[:55], arguments[55:])
    elif shape == "padding":
        parts = (arguments, " \t\r\n")
    else:
        parts = (arguments,)
    chunks = [opening, tool_header]
    for part in parts:
        delta = copy.deepcopy(fragment)
        delta["choices"][0]["delta"]["tool_calls"][0]["function"]["arguments"] = part
        chunks.append(delta)
    if finish_reason is not None:
        finish["choices"][0]["finish_reason"] = finish_reason
        chunks.append(finish)
    raw = sse(chunks, done=done)
    with endpoint(lambda handler, _req, _n: send(handler, raw=raw, stream=True)) as (access, requests):
        path = tmp_path / "access.json"
        path.write_text(json.dumps(access.public_dict()))
        assert main(["run", "--service-access", str(path), "--select", "工程验收49-01",
                     "--execute", "--max-requests", "1"]) == exit_status
        report = json.loads(capsys.readouterr().out)
        assert len(requests) == report["actual_requests"] == report["planned_requests"] == 1
        assert report["status"] == {0: "passed", 1: "failed", 2: "incomplete"}[exit_status]
        assert report["gate_summary"]["status"] == report["status"]
        assert report["gate_summary"]["required_cases"] == 1
        assert report["gate_summary"]["failures"] == (["工程验收49-01"] if exit_status == 1 else [])
        row, = report["results"]
        assert row["status"] == {0: "passed", 1: "failed", 2: "inconclusive"}[exit_status]
        assert row["failure_class"] is None
        assert {p["code"] for p in row["problems"]} == (
            ({"response_incomplete"} if wire_codes else set()) | ({argument_code} if argument_code else set())
        )
        response = evidence(report)["response"]
        assert response["finish_reason"] == finish_reason
        assert response["done"] == done and response["incomplete"] == (not done)
        assert response["raw"] == raw and response["calls"][0]["arguments"] == "".join(parts)
        assert {error["code"] for error in response["errors"]} == wire_codes
        assert all(error["category"] == "incomplete" for error in response["errors"])
        if shape == "padding":
            problem = next(p for p in row["problems"] if p["code"] == argument_code)
            assert problem["actual"] == 1
        if payload_length is not None and done:
            problem, = row["problems"]
            assert problem["actual"] == payload_length and problem["expected"] == len("".join(parts))
            assert problem["path"] == ["response", "calls", 0, "arguments"]


@pytest.mark.parametrize(("indices", "exit_status", "gate_status", "codes"), [
    ([0, 1], 0, "passed", set()),
    ([0], 2, "incomplete", {"stream_scenario_unobserved"}),
    ([0, 1, 0], 1, "failed", {"stream_tool_index_order"}),
    ([1], 1, "failed", {"stream_tool_index_order", "stream_scenario_unobserved"}),
    ([], 1, "failed", {"tool_call_missing"}),
])
def test_tool_history_gate_requires_cluster_evidence(endpoint, tmp_path, capsys, indices, exit_status, gate_status, codes):
    opening, _, _, finish, _ = frames()
    chunks = [opening]
    for index in dict.fromkeys(indices):
        chunks.append({"choices": [{"index": 0, "delta": {"tool_calls": [
            {"index": index, **call(name="lookup_bay", id=f"opaque-bay-{index}", arguments="")}
        ]}, "finish_reason": None}]})
        chunks.append({"choices": [{"index": 0, "delta": {"tool_calls": [
            {"index": index, "function": {"arguments": json.dumps({"route": ("R2", "L6")[index]})}}
        ]}, "finish_reason": None}]})
    if indices == [0, 1, 0]:
        chunks.append({"choices": [{"index": 0, "delta": {"tool_calls": [
            {"index": 0, "function": {"arguments": " "}}
        ]}, "finish_reason": None}]})
    if not indices:
        finish["choices"][0]["finish_reason"] = "stop"
    chunks.append(finish)
    with endpoint(lambda handler, _req, _n: send(handler, raw=sse(chunks), stream=True)) as (access, requests):
        access_path = tmp_path / "history-access.json"
        access_path.write_text(json.dumps(access.public_dict()))
        assert main(["run", "--service-access", str(access_path), "--select", "共享-tool-01",
                     "--execute", "--max-requests", "1"]) == exit_status
        report = json.loads(capsys.readouterr().out)
        assert len(requests) == report["actual_requests"] == report["planned_requests"] == 1
        assert requests[0]["parallel_tool_calls"] is True
        gate = report["gate_summary"]
        assert report["status"] == gate["status"] == gate_status
        assert gate["required_cases"] == 1
        row, = report["results"]
        assert gate["gaps"] == ([row["id"]] if gate_status == "incomplete" else [])
        assert gate["failures"] == ([row["id"]] if gate_status == "failed" else [])
        assert row["status"] == ("inconclusive" if gate_status == "incomplete" else gate_status)
        assert {p["code"] for p in row["problems"]} == codes


@pytest.mark.parametrize(("fault", "exit_status", "row_status", "code"), [
    (None, 0, "passed", None),
    ("late_text", 1, "failed", "stream_content_after_tools"),
    ("one_tool", 2, "inconclusive", "stream_scenario_unobserved"),
    ("mixed_keys", 1, "failed", "stream_channel_keys_overlap"),
    ("pending_zero", 1, "passed", None),
])
def test_p0_and_p1_both_control_required_stream_gate(endpoint, tmp_path, capsys, fault, exit_status, row_status, code):
    def responder(handler, req, _n):
        first, header, arguments, finish, _ = frames()
        chunks = [first]
        internal = req.get("stream_options", {}).get("include_internal_content")
        if not req.get("tools"):
            if req.get("reasoning_effort") == "max":
                chunks.append({"choices": [{"index": 0, "delta": {"reasoning_content": "compare"}, "finish_reason": None}]})
            chunks.append({"choices": [{"index": 0, "delta": {"content": "Local response"}, "finish_reason": None}]})
            finish["choices"][0]["finish_reason"] = "stop"
        else:
            header_call = header["choices"][0]["delta"]["tool_calls"][0]
            header_call["function"]["name"] = req["tools"][0]["function"]["name"]
            chunks.extend([header, arguments])
            if not internal and fault != "one_tool":
                second, fragment = copy.deepcopy(header), copy.deepcopy(arguments)
                second["choices"][0]["delta"]["tool_calls"][0].update(index=1, id="call_1")
                fragment["choices"][0]["delta"]["tool_calls"][0]["index"] = 1
                if fault == "late_text":
                    chunks.append({"choices": [{"index": 0, "delta": {"content": ""}, "finish_reason": None}]})
                elif fault == "mixed_keys":
                    arguments["choices"][0]["delta"]["tool_calls"][0]["function"]["arguments"] = '{"sample":"M4"}'
                    fragment["choices"][0]["delta"]["tool_calls"][0]["function"]["arguments"] = '{"sample":"V8"}'
                    second["choices"][0]["delta"]["content"] = ""
                chunks.extend([second, fragment])
        if internal:
            # Wire the official mode-dependent opening sequence into the pending
            # score slots: think 163587,39964,163589; non-think 163587,12092,163589.
            opening = ([163587, 39964, 163589] if req.get("reasoning_effort") != "none"
                       else [163587, 12092, 163589])
            chunks[0]["choices"][0]["internal_content"] = [
                {"token_ids": [opening[0]], "logprobs": [-9999.0]}, {"token_ids": [opening[1]], "logprobs": [-9999.0]},
            ]
            pending_score = 0.0 if fault == "pending_zero" and req.get("reasoning_effort") == "max" else -9999.0
            chunks[1]["choices"][0]["internal_content"] = [{"token_ids": [opening[2], 47], "logprobs": [pending_score, 0.0]}]
            for chunk in chunks[2:]:
                chunk["choices"][0]["internal_content"] = [{"token_ids": [81, 93], "logprobs": [-0.25, -9999.0]}]
        send(handler, raw=sse([*chunks, finish]), stream=True)

    with endpoint(responder) as (access, requests):
        path, saved = tmp_path / "stream-access.json", tmp_path / "stream-plan.json"
        path.write_text(json.dumps(access.public_dict()))
        p1_case = "共享-assemble-01" if fault == "mixed_keys" else "工程验收50-01"
        assert main(["plan", "--service-access", str(path), "--select", "共享-render-02",
                     "--select", p1_case, "--max-requests", "4", "--out", str(saved)]) == 0
        plan = json.loads(capsys.readouterr().out)
        assert main(["doctor", "--service-access", str(path), "--plan", str(saved)]) == 0
        assert not json.loads(capsys.readouterr().out)["endpoint_probe"] and not requests
        args = ["run", "--service-access", str(path), "--plan", str(saved), "--execute"]
        if fault == "mixed_keys":
            assert plan["opt_in_cases"] == [p1_case]
            assert main(args) == 2
            blocked = json.loads(capsys.readouterr().out)
            assert blocked["error"]["code"] == "opt_in_ack_required"
            assert blocked["endpoint_requests"] == 0 and not requests
            args.append("--allow-opt-in")
        assert main(args) == exit_status
        report = json.loads(capsys.readouterr().out)
        assert report["plan_sha256"] == plan["plan_sha256"]
        assert len(requests) == report["actual_requests"] == report["planned_requests"] == 4
        assert report["status"] == {0: "passed", 1: "failed", 2: "incomplete"}[exit_status]
        gate = report["gate_summary"]
        assert gate["required_cases"] == 2
        rows = [row["status"] for row in report["results"]]
        if fault == "pending_zero":
            assert gate["status"] == "failed" and gate["failures"] == ["共享-render-02"]
            assert rows == ["passed", "failed", "passed", "passed"]
            problem, = report["results"][1]["problems"]
            assert problem["code"] == "stream_internal_pending_logprob_invalid"
            assert (problem["expected"], problem["actual"]) == (-9999.0, 0.0)
            assert problem["path"] == ["response", "chunks", 1, "choices", 0, "internal_content", 0, "logprobs", 0]
            assert not evidence(report, 1)["response"]["errors"]
        else:
            assert gate["status"] == report["status"]
            assert gate["failures"] == ([p1_case] if exit_status == 1 else [])
            assert gate["gaps"] == ([p1_case] if exit_status == 2 else [])
            assert rows == ["passed", "passed", "passed", row_status]
        last = report["results"][-1]
        assert last["id"] == p1_case and last["role"] == "gate"
        assert {problem["code"] for problem in last["problems"]} == ({code} if code else set())
        if fault == "mixed_keys":
            assert requests[-1]["parallel_tool_calls"] is True and requests[-1]["reasoning_effort"] == "max"
            assert last["problems"][0]["path"] == ["response", "chunks", 3, "choices", 0, "delta"]
            assert last["problems"][0]["actual"] == ["content", "tool_calls"]
        assert all(evidence(report, index)["request_sent"] for index in range(4))


@pytest.mark.parametrize(("selector", "budget", "option"), [
    ("共享-render-02", 3, "internal"), ("工程验收48-01", 2, "logprobs"),
])
def test_rejected_stream_options_fail_instead_of_skipping(endpoint, selector, budget, option):
    def reject(handler, req, _n):
        if option == "logprobs" and not req.get("logprobs"):
            start, _, _, finish, _ = frames()
            text = {"choices": [{"index": 0, "delta": {"content": "Plain response"}, "finish_reason": None}]}
            finish["choices"][0]["finish_reason"] = "stop"
            return send(handler, raw=sse([start, text, finish]), stream=True)
        send(handler, 400, {"error": {"type": "invalid_request_error", "message": "synthetic option rejection"}})

    with endpoint(reject) as (access, requests):
        report = runtime.run_plan(catalog_plan(selector), access, max_requests=budget)
        assert report["status"] == "failed" and report["stop_reason"] is None
        assert len(requests) == report["actual_requests"] == budget
        assert report["results"][0]["status"] == "failed"
        assert report["results"][0]["problems"][0]["code"] == "http_status_mismatch"
        assert evidence(report)["request_sent"]
        if option == "logprobs":
            assert requests[0]["logprobs"] is True and requests[0]["top_logprobs"] == 20
            assert report["results"][1]["status"] == "passed"
        else:
            assert all(req["stream_options"] == {"include_internal_content": True} for req in requests)


@pytest.mark.parametrize("fault", [None, "selected_with_bytes", "selected_null_bytes", "candidate_null_bytes"])
def test_logprob_token_encoding_is_checked_independently_of_bytes(endpoint, fault):
    invalid_text = chr(0xD800)

    def responder(handler, req, _n):
        start, _, _, finish, _ = frames()
        choice = {"index": 0, "delta": {"content": "café"}, "finish_reason": None}
        finish["choices"][0]["finish_reason"] = "stop"
        if req.get("logprobs"):
            top = [{"token": chr(0x3B1 + i), "logprob": None, "bytes": None} for i in range(20)]
            entry = {"token": "café", "logprob": -1, "bytes": None, "top_logprobs": top}
            if fault == "candidate_null_bytes":
                top[0]["token"] = invalid_text
            elif fault:
                entry["token"] = invalid_text
                if fault == "selected_with_bytes":
                    entry["bytes"] = [97]
            choice["logprobs"] = {"content": [entry]}
            finish["choices"][0]["logprobs"] = {"content": []}
        send(handler, raw=sse([start, {"choices": [choice]}, finish]), stream=True)

    with endpoint(responder) as (access, requests):
        report = runtime.run_plan(catalog_plan("工程验收48-01"), access, max_requests=2)
        want = "failed" if fault else "passed"
        assert report["status"] == want and len(requests) == report["actual_requests"] == 2
        assert [row["status"] for row in report["results"]] == [want, "passed"]
        response = evidence(report)["response"]
        assert not response["errors"] and not response["invalid_utf8"]
        if fault:
            assert r"\ud800" in response["raw"]
            entry = response["chunks"][1]["choices"][0]["logprobs"]["content"][0]
            path = ["response", "chunks", 1, "choices", 0, "logprobs", "content", 0]
            if fault == "candidate_null_bytes":
                entry = entry["top_logprobs"][0]
                path.extend(["top_logprobs", 0])
            problem, = report["results"][0]["problems"]
            assert problem["code"] == "stream_logprob_entry_invalid" and problem["path"] == [*path, "token"]
            assert entry["token"] == invalid_text


@pytest.mark.parametrize("done", [False, True])
def test_http_timeout_retains_partial_or_done_bytes(endpoint, done):
    release = threading.Event()
    raw = sse(frames(), done=done)
    def stall(handler, req, n):
        handler.send_response(200)
        handler.send_header("Content-Type", "text/event-stream")
        handler.send_header("Content-Length", str(len(raw.encode()) + 1024))
        handler.end_headers()
        handler.wfile.write(raw.encode())
        handler.wfile.flush()
        release.wait(2)
    try:
        with endpoint(stall) as (access, requests):
            report = runtime.run_plan(catalog_plan("共享-assemble-05"), access, max_requests=1, timeout=0.5)
            assert report["status"] == "execution_invalid"
            assert len(requests) == 1
            response = evidence(report)["response"]
            assert response["raw"] == raw
            assert response["done"] == done
            assert response["chunks"]
            assert response["incomplete"]
    finally:
        release.set()


@pytest.mark.parametrize("content", ["[]", "null", "{}", '{"other":1}'])
def test_http_tools_combination_rejects_wrong_json(endpoint, content):
    with endpoint(lambda h, req, n: send(h, body=completion(content))) as (access, requests):
        report = runtime.run_plan(catalog_plan("工程验收57-06"), access, max_requests=2)
        assert report["status"] != "passed"
        assert report["results"][0]["status"] == "failed"
        assert any(p["code"] == "content_schema_mismatch" for p in report["results"][0]["problems"])


def test_http_secret_echo_redacts_stdout_markdown_json_and_raw(endpoint, tmp_path, capsys):
    key = "synthetic-loopback-secret"
    with endpoint(lambda h, req, n: send(h, body=completion(calls=[call(name=key)]))) as (access, requests):
        path = tmp_path / "access.json"
        path.write_text(json.dumps(access.public_dict()))
        assert main(["run", "--service-access", str(path), "--select", "共享-constrain-01",
                     "--max-requests", "2", "--execute"]) == 1
        output = capsys.readouterr().out
        assert key not in output
        report = json.loads(output)
        for file in Path(report["run_dir"]).iterdir():
            assert key not in file.read_text(), file
        assert any(p["actual"] == "[REDACTED]" for p in report["results"][0]["problems"])
        assert "tool_name_undeclared" in Path(report["run_dir"], "report.md").read_text()


def test_http_repeat_history_and_mode_override_are_isolated(endpoint):
    def respond(handler, req, n):
        count = 100 if n <= 2 else 200
        usage = {"prompt_tokens": count, "completion_tokens": 3, "total_tokens": count + 3}
        if req["stream"]:
            send(handler, raw=sse([
                {"choices": [{"index": 0, "delta": {"role": "assistant", "content": "OK"}, "finish_reason": None}]},
                {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
                {"choices": [], "usage": usage},
            ]), stream=True)
        else:
            send(handler, body=completion(usage=usage))
    with endpoint(respond) as (access, requests):
        report = runtime.run_plan(catalog_plan("工程验收15-01", repeat=2), access, max_requests=4)
        assert report["status"] == "passed"
        assert len(requests) == 4
        assert [request["stream"] for request in requests] == [False, True, False, True]
        assert len({row["evidence"] for row in report["results"]}) == 4


def test_frozen_agent_flow_reports_structured_failure_and_evidence(endpoint, tmp_path, capsys):
    from novita_self_test.contracts import validate_contract
    def respond(handler, request, n):
        if request["stream"]:
            chunks = frames()
            chunks[1]["choices"][0]["delta"]["tool_calls"][0]["function"]["name"] = "unexpected"
            send(handler, raw=sse(chunks), stream=True)
        else:
            send(handler, body=completion(calls=[call(name="unexpected")]))
    with endpoint(respond) as (access, requests):
        path, plan_path = tmp_path / "access.json", tmp_path / "plan.json"
        path.write_text(json.dumps(access.public_dict()))
        assert main(["plan", "--select", "共享-constrain-01", "--service-access", str(path),
                     "--max-requests", "2", "--out", str(plan_path)]) == 0
        plan = json.loads(capsys.readouterr().out)
        validate_contract(plan, "plan.schema.json")
        assert plan["schema_version"] == 1
        assert plan["executable"] and plan["request_budget"] == 2
        assert main(["doctor", "--plan", str(plan_path), "--service-access", str(path)]) == 0
        validate_contract(json.loads(capsys.readouterr().out), "doctor.schema.json")
        assert not requests
        assert main(["run", "--plan", str(plan_path), "--service-access", str(path), "--execute"]) == 1
        report = json.loads(capsys.readouterr().out)
        validate_contract(report, "report.schema.json")
        assert report["schema_version"] == 1
        assert len(requests) == report["actual_requests"] == 2
        assert report["plan_sha256"] == plan["plan_sha256"]
        for row in report["results"]:
            assert row["problems"][0]["code"] == "tool_name_undeclared"
            assert row["knowledge"] and row["likely_components"]
            raw = json.loads(Path(report["run_dir"], row["evidence"]).read_text())
            validate_contract(raw, "evidence.schema.json")
            assert raw["schema_version"] == 1
            assert raw["result"]["problems"][0]["actual"] == "unexpected"


@pytest.mark.parametrize("override", [
    ["--model", "kimi-k31-pro"], ["--select", "all"], ["--repeat", "2"],
    ["--timeout", "120"], ["--max-requests", "3"],
])
def test_frozen_plan_cli_rejects_expansion_or_reselection_with_zero_requests(endpoint, tmp_path, capsys, override):
    with endpoint(lambda h, req, n: send(h, body=completion())) as (access, requests):
        access_path, plan_path = tmp_path / "access.json", tmp_path / "plan.json"
        access_path.write_text(json.dumps(access.public_dict()))
        assert main(["plan", "--select", "共享-constrain-01", "--service-access", str(access_path),
                     "--max-requests", "2", "--out", str(plan_path)]) == 0
        capsys.readouterr()
        assert main(["run", "--plan", str(plan_path), "--service-access", str(access_path), "--execute", *override]) == 2
        result = json.loads(capsys.readouterr().out)
        assert result["error"]["code"] == "plan_override_invalid"
        assert result["endpoint_requests"] == 0
        assert not requests


def test_frozen_plan_tamper_and_target_change_have_zero_traffic(endpoint, tmp_path, capsys):
    with endpoint(lambda h, req, n: send(h, body=completion())) as (access, requests):
        access_path, plan_path = tmp_path / "access.json", tmp_path / "plan.json"
        access_path.write_text(json.dumps(access.public_dict()))
        assert main(["plan", "--service-access", str(access_path), "--out", str(plan_path)]) == 0
        plan = json.loads(capsys.readouterr().out)
        plan["request_budget"] = 0
        plan_path.write_text(json.dumps(plan))
        assert main(["run", "--plan", str(plan_path), "--service-access", str(access_path), "--execute"]) == 2
        assert json.loads(capsys.readouterr().out)["error"]["code"] == "plan_integrity_invalid"
        plan["request_budget"] = 13
        plan_path.write_text(json.dumps(plan))
        changed = access.public_dict()
        changed["served_model"] = "wrong-model"
        access_path.write_text(json.dumps(changed))
        assert main(["run", "--plan", str(plan_path), "--service-access", str(access_path), "--execute"]) == 2
        assert json.loads(capsys.readouterr().out)["error"]["code"] == "plan_target_mismatch"
        assert not requests


def test_frozen_run_lowered_budget_and_missing_opt_in_ack_send_nothing(endpoint, tmp_path, capsys):
    with endpoint(lambda h, req, n: send(h, body=completion())) as (access, requests):
        access_path, plan_path = tmp_path / "access.json", tmp_path / "plan.json"
        access_path.write_text(json.dumps(access.public_dict()))
        for selector, ceiling, extra, expected in [
            ("共享-constrain-01", 2, ["--max-requests", "1"], "request_budget_exceeded"),
            ("工程验收27-01", 1, [], "opt_in_ack_required"),
        ]:
            assert main(["plan", "--service-access", str(access_path), "--select", selector,
                         "--max-requests", str(ceiling), "--out", str(plan_path)]) == 0
            capsys.readouterr()
            assert main(["run", "--plan", str(plan_path), "--service-access", str(access_path), "--execute", *extra]) == 2
            error = json.loads(capsys.readouterr().out)
            assert error["error"]["code"] == expected
            assert error["endpoint_requests"] == 0
        assert not requests


def test_invalid_utf8_retains_offsets_hash_and_timing_and_never_passes(endpoint):
    def respond(handler, request, n):
        payload = json.dumps(completion("replacement")).encode().replace(b"replacement", b"bad\xff")
        handler.send_response(200)
        handler.send_header("Content-Type", "application/json")
        handler.send_header("Content-Length", str(len(payload)))
        handler.end_headers()
        handler.wfile.write(payload)
    with endpoint(respond) as (access, requests):
        report = runtime.run_plan(catalog_plan("共享-sample-02"), access, max_requests=1)
        assert report["status"] == "failed"
        value = evidence(report)["response"]
        assert value["invalid_utf8"][0]["bytes_hex"] == "ff"
        assert value["raw_bytes_sha256"]
        assert value["timing"]["received_bytes"] > 0
        assert value["timing"]["elapsed_seconds"] >= value["timing"]["first_byte_seconds"]


def test_actual_service_call_identity_binds_to_canned_followup_and_is_frozen(endpoint):
    from novita_self_test.execution_plan import create_plan
    def respond(handler, request, n):
        followup = request["tool_choice"] == "none"
        if followup:
            previous = request["messages"][-3]
            result = request["messages"][-2]
            assert previous["role"] == "assistant"
            assert previous["tool_calls"][0]["id"] == "actual_generated_77"
            assert result["tool_call_id"] == "actual_generated_77"
            assert "WEATHER_OK" in result["content"]
            if request["stream"]:
                send(handler, stream=True, raw=sse([
                    {"choices": [{"index": 0, "delta": {"role": "assistant", "content": '{"verification_code":"WEATHER_OK"}'}, "finish_reason": None}]},
                    {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}]))
            else:
                send(handler, body=completion('{"verification_code":"WEATHER_OK"}'))
        elif request["stream"]:
            chunks = frames()
            chunks[1]["choices"][0]["delta"]["tool_calls"][0]["id"] = "actual_generated_77"
            send(handler, stream=True, raw=sse(chunks))
        else:
            send(handler, body=completion(calls=[call(id="actual_generated_77")]))
    with endpoint(respond) as (access, requests):
        plan = create_plan(model="kimi-k31-pro", selectors=["工程验收27-03"], service=access, max_requests=4)
        assert plan["units"][1]["binding_sha256"]
        report = runtime.run_plan(plan, access, max_requests=4)
        assert report["status"] == "passed"
        assert report["actual_requests"] == len(requests) == 4
        assert evidence(report, 1)["request"]["messages"][-2]["tool_call_id"] == "actual_generated_77"


def test_failed_parent_skips_bound_followup_without_spending_its_budget(endpoint):
    with endpoint(lambda h, req, n: send(h, body=completion(calls=[call(name="wrong")]))) as (access, requests):
        plan = catalog_plan("工程验收27-03")
        plan["cases"][0]["modes"] = ["nonstream"]
        plan["request_budget"] = 2
        report = runtime.run_plan(plan, access, max_requests=2)
        assert report["status"] == "failed"
        assert len(requests) == 1
        assert report["results"][1]["status"] == "not_run"


@pytest.mark.parametrize("repeat", [1, 2])
def test_failed_report_replans_whole_case_for_new_runtime_and_compares_offline(endpoint, tmp_path, capsys, repeat):
    broken = True
    def respond(handler, request, n):
        if request["stream"]:
            chunks = frames()
            if broken:
                chunks[1]["choices"][0]["delta"]["tool_calls"][0]["function"]["name"] = "wrong"
            send(handler, stream=True, raw=sse(chunks))
        else:
            send(handler, body=completion(calls=[call(name="wrong" if broken else "get_weather")]))
    with endpoint(respond) as (access, requests):
        path, plan_path = tmp_path / "access.json", tmp_path / "plan.json"
        path.write_text(json.dumps(access.public_dict()))
        budget = str(2 * repeat)
        assert main(["run", "--select", "共享-constrain-01", "--repeat", str(repeat), "--service-access", str(path), "--max-requests", budget, "--execute"]) == 1
        first = json.loads(capsys.readouterr().out)
        before = Path(first["run_dir"]) / "report.json"
        changed = access.public_dict()
        changed["runtime_id"] = "synthetic-fixed-runtime"
        path.write_text(json.dumps(changed))
        assert main(["plan", "--failed-from", str(before), "--service-access", str(path), "--max-requests", "2"]) == 2
        error = json.loads(capsys.readouterr().out)
        assert error["error"]["code"] == "retest_repeat_required"
        assert error["error"]["expected"]["baseline_repeat"] == repeat
        if repeat == 2:
            assert main(["plan", "--failed-from", str(before), "--repeat", "1", "--service-access", str(path), "--max-requests", "2"]) == 0
            changed_plan = json.loads(capsys.readouterr().out)
            assert changed_plan["retest"]["repeat_changed"] and changed_plan["request_budget"] == 2
        assert main(["plan", "--failed-from", str(before), "--repeat", str(repeat), "--service-access", str(path), "--max-requests", budget, "--out", str(plan_path)]) == 0
        plan = json.loads(capsys.readouterr().out)
        assert not plan["retest"]["repeat_changed"]
        assert plan["retest"]["baseline_units"] == 2 * repeat
        assert [case["id"] for case in plan["cases"]] == ["共享-constrain-01"]
        assert len(requests) == 2 * repeat
        broken = False
        assert main(["run", "--plan", str(plan_path), "--service-access", str(path), "--execute"]) == 0
        second = json.loads(capsys.readouterr().out)
        after = Path(second["run_dir"]) / "report.json"
        assert len(requests) == 4 * repeat
        assert main(["compare", "--baseline", str(before), "--candidate", str(after)]) == 0
        result = json.loads(capsys.readouterr().out)
        assert result["changes"][0]["transition"] == "fixed"
        assert result["endpoint_requests"] == 0
        assert len(requests) == 4 * repeat


def test_cli_compare_reports_both_fixed_and_regressed_modes(endpoint, tmp_path, capsys):
    candidate = False
    def respond(handler, request, n):
        wrong = request["stream"] if candidate else not request["stream"]
        if request["stream"]:
            chunks = frames()
            if wrong:
                chunks[1]["choices"][0]["delta"]["tool_calls"][0]["function"]["name"] = "wrong"
            send(handler, stream=True, raw=sse(chunks))
        else:
            send(handler, body=completion(calls=[call(name="wrong" if wrong else "get_weather")]))
    with endpoint(respond) as (access, requests):
        path = tmp_path / "access.json"
        path.write_text(json.dumps(access.public_dict()))
        reports = []
        for is_candidate in (False, True):
            candidate = is_candidate
            assert main(["run", "--service-access", str(path), "--select", "共享-constrain-01", "--max-requests", "2", "--execute"]) == 1
            value = json.loads(capsys.readouterr().out)
            reports.append(str(Path(value["run_dir"]) / "report.json"))
        assert len(requests) == 4
        assert main(["compare", "--baseline", reports[0], "--candidate", reports[1]]) == 1
        result = json.loads(capsys.readouterr().out)
        assert result["status"] == "failed"
        assert [unit["transition"] for unit in result["changes"][0]["units"]] == ["fixed", "regressed"]
        assert len(requests) == 4


def test_opt_in_requires_ack_before_any_http(endpoint):
    with endpoint(lambda h, req, n: send(h, body=completion())) as (access, requests):
        with pytest.raises(ConfigError, match="allow-opt-in"):
            runtime.run_plan(catalog_plan("工程验收27-01"), access, max_requests=1)
        assert not requests
