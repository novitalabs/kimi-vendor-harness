from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from novita_self_test import capability_runtime as runtime
from novita_self_test.capability_runtime import (
    CapabilityClient, Reply, assert_reply, parse_reply, run_plan, service_failure,
)
from novita_self_test.case_catalog import load_cases
from novita_self_test.config import ConfigError, ServiceAccess
from novita_self_test.contracts import oracle_validator
from novita_self_test.request_preparation import materialize_step
from novita_self_test.wire_issue import WireIssue


def completion(content: Any = "OK", *, calls=None, finish: Any = "stop", usage=None):
    message = {"role": "assistant", "content": content}
    if calls is not None:
        message["tool_calls"] = calls
    return {"id": "chatcmpl-test", "model": "fake", "object": "chat.completion", "created": 0,
            "choices": [{"index": 0, "message": message, "finish_reason": finish}],
            "usage": usage or {"prompt_tokens": 2, "completion_tokens": 3, "total_tokens": 5}}


def tool_call(name="get_weather", arguments='{"city":"Beijing"}', id="get_weather_0"):
    return {"id": id, "type": "function", "function": {"name": name, "arguments": arguments}}


def stream_frames():
    return [
        {"choices": [{"index": 0, "delta": {"role": "assistant", "content": ""}, "finish_reason": None}]},
        {"choices": [{"index": 0, "delta": {"tool_calls": [{"index": 0, **tool_call(arguments="")}]}, "finish_reason": None}]},
        {"choices": [{"index": 0, "delta": {"tool_calls": [{"index": 0, "function": {"arguments": '{"city":"Bei'}}]}, "finish_reason": None}]},
        {"choices": [{"index": 0, "delta": {"tool_calls": [{"index": 0, "function": {"arguments": 'jing"}'}}]}, "finish_reason": None}]},
        {"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]},
        {"choices": [], "usage": {"prompt_tokens": 2, "completion_tokens": 3, "total_tokens": 5}},
    ]


def sse(frames, done=True):
    return "\n\n".join("data: " + json.dumps({"id": "chatcmpl-test", "model": "fake", "object": "chat.completion.chunk", "created": 0, **item}) for item in frames) + ("\n\ndata: [DONE]\n\n" if done else "\n\n")


def choice_frame(delta, finish=None):
    return {"choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}


@pytest.fixture(scope="module")
def pattern_step():
    # This request shape and oracle are unit-test data, not a capability case.
    return {
        "thinking": False,
        "request": {
            "messages": [{
                "role": "user", "content": "Call mark_sample once. Copy the full strings exactly: label=「琥珀」, control=「雨燕」.",
            }],
            "tools": [{"type": "function", "function": {
                "name": "mark_sample", "strict": True,
                "parameters": {
                    "type": "object", "required": ["label", "control"], "additionalProperties": False,
                    "properties": {"label": {"type": "string", "pattern": r"\S", "minLength": 1}, "control": {"type": "string"}},
                },
            }}],
            "tool_choice": "required",
        },
        "expect": {
            "status": 200, "tools": "required", "tool_names": ["mark_sample"], "max_calls": 1,
            "finish_reason": "tool_calls", "reasoning": False,
            "arguments_schema": {
                "type": "object", "required": ["label", "control"], "additionalProperties": False,
                "properties": {"label": {"const": "琥珀"}, "control": {"const": "雨燕"}},
            },
        },
    }


def test_unanchored_pattern_request_leaves_value_and_control_unforced(pattern_step):
    request = pattern_step["request"]
    tool, = request["tools"]
    assert tool["type"] == "function" and tool["function"]["strict"] is True
    assert pattern_step["thinking"] is False and request["tool_choice"] == "required"
    wire_schema = oracle_validator(tool["function"]["parameters"])
    assert wire_schema.is_valid({"label": " 琥 ", "control": ""})
    assert not wire_schema.is_valid({"label": "琥"})
    assert not wire_schema.is_valid({"label": "琥", "control": "雨", "extra": "x"})


@pytest.mark.parametrize("stream", [False, True], ids=["nonstream", "sse"])
@pytest.mark.parametrize("arguments,wire_valid,field", [
    pytest.param({"control": "雨燕", "label": "琥珀"}, True, None, id="full-values"),
    pytest.param({"label": "琥", "control": "雨燕"}, True, "label", id="short-patterned-value"),
    pytest.param({"label": "琥珀", "control": "雨"}, True, "control", id="short-control-value"),
    pytest.param({"label": " ", "control": "雨燕"}, False, "label", id="wire-schema-invalid"),
])
def test_unanchored_pattern_compares_full_decoded_values(pattern_step, stream, arguments, wire_valid, field):
    function = pattern_step["request"]["tools"][0]["function"]
    assert oracle_validator(function["parameters"]).is_valid(arguments) is wire_valid
    # The complete control reverses the oracle's key order and may escape Unicode.
    actual = pattern_reply(function["name"], json.dumps(arguments, ensure_ascii=not stream), "tool_calls", stream=stream)
    expect = pattern_step["expect"]
    problems = assert_reply(actual, expect, [])
    assert runtime._outcome(actual, expect, problems) == (("passed" if field is None else "failed"), None)
    assert [(p["code"], p["path"]) for p in problems] == (
        [] if field is None else [("arguments_schema_mismatch", ["calls", 0, "arguments", field])]
    )


def pattern_reply(name, arguments, finish, *, stream):
    if not stream:
        raw = json.dumps(completion(None, calls=[tool_call(name, arguments)], finish=finish))
        return parse_reply(200, raw, stream=False)
    split = len(arguments) // 2
    chunks = [choice_frame({"role": "assistant", "content": ""}),
              choice_frame({"tool_calls": [{"index": 0, **tool_call(name, "")}]}),
              *(choice_frame({"tool_calls": [{"index": 0, "function": {"arguments": part}}]})
                for part in (arguments[:split], arguments[split:]))]
    if finish is not None:
        chunks.append(choice_frame({}, finish))
    return parse_reply(200, sse(chunks, done=finish is not None), stream=True)


@pytest.mark.parametrize("stream", [False, True], ids=["nonstream", "sse"])
@pytest.mark.parametrize("finish,status,code", [
    ("tool_calls", "failed", "arguments_json_invalid"),
    ("length", "inconclusive", "output_truncated"),
    (None, "inconclusive", "response_incomplete"),
], ids=["finished-invalid-json", "length", "missing-finish"])
def test_unanchored_pattern_distinguishes_invalid_and_unfinished_json(pattern_step, stream, finish, status, code):
    name = pattern_step["request"]["tools"][0]["function"]["name"]
    actual = pattern_reply(name, '{"label":"琥', finish, stream=stream)
    expect = pattern_step["expect"]
    problems = assert_reply(actual, expect, [])
    assert runtime._outcome(actual, expect, problems) == (status, None)
    assert {p["code"] for p in problems} == {code}


def offline_stop_evidence(reply: Reply, sentinel: str, prefix: str) -> str:
    """Check synthetic replies only; neither match nor apply a stop sequence."""
    expect = {"status": 200, "finish_reason": "stop", "tools": "none"}
    status, _ = runtime._outcome(reply, expect, assert_reply(reply, expect, []))
    if status != "passed":
        return status
    if sentinel not in reply.reasoning:
        return "missing_reasoning_sentinel"
    if sentinel in reply.content:
        return "public_sentinel_leak"
    if reply.content != prefix:
        return "wrong_public_prefix"
    return "matched_evidence"


@pytest.mark.parametrize("stream", [False, True], ids=["nonstream", "sse"])
@pytest.mark.parametrize("reasoning,content,finish,expected", [
    pytest.param(("Note ~CU", "T~ in the plan."), ("fe", "rn"), "stop", "matched_evidence", id="complete"),
    pytest.param(("Note ~CU", "T~ in the plan."), ("fern~CU", "T~moss"), "stop", "public_sentinel_leak", id="sentinel-leaked"),
    pytest.param(("Note ~CU", "T~ in the plan."), ("fern~CU",), "stop", "wrong_public_prefix", id="partial-leak"),
    pytest.param(("Note ~CU", "T~ in the plan."), (), "stop", "wrong_public_prefix", id="prefix-lost"),
    pytest.param(("Note ~CU",), ("fern",), "stop", "missing_reasoning_sentinel", id="reasoning-witness-missing"),
    pytest.param(("Note ~CUT~",), ("fern",), "length", "inconclusive", id="length"),
])
def test_stop_evidence_keeps_reasoning_sentinel_and_only_the_public_prefix(stream, reasoning, content, finish, expected):
    if stream:
        raw = sse([choice_frame({"role": "assistant"}),
                   *(choice_frame({"reasoning_content": part}) for part in reasoning),
                   *(choice_frame({"content": part}) for part in content), choice_frame({}, finish)])
    else:
        body = completion("".join(content), finish=finish)
        body["choices"][0]["message"]["reasoning_content"] = "".join(reasoning)
        raw = json.dumps(body)
    # The intended untruncated public text is fern~CUT~moss.
    reply = parse_reply(200, raw, stream=stream)
    assert offline_stop_evidence(reply, "~CUT~", "fern") == expected


@pytest.mark.parametrize("finish,done,status,wire_code", [
    (True, False, "inconclusive", "stream_done_missing"),
    (False, False, "inconclusive", "stream_finish_count_invalid"),
    (False, True, "failed", "stream_done_before_finish"),
], ids=["no-done", "no-finish-or-done", "done-without-finish"])
def test_stop_evidence_needs_sse_finish_and_done(finish, done, status, wire_code):
    chunks = [choice_frame({"role": "assistant"}), choice_frame({"reasoning_content": "~CUT~"}),
              choice_frame({"content": "fern"})]
    if finish:
        chunks.append(choice_frame({}, "stop"))
    reply = parse_reply(200, sse(chunks, done=done), stream=True)
    assert wire_code in {error.code for error in reply.errors}
    assert offline_stop_evidence(reply, "~CUT~", "fern") == status


def test_parse_stream_merges_tool_deltas_and_requires_done():
    reply = parse_reply(200, sse(stream_frames()), stream=True)
    assert not reply.errors
    assert reply.done
    assert reply.calls[0]["arguments"] == '{"city":"Beijing"}'
    assert reply.finish_reason == "tool_calls"
    assert reply.usage == {"prompt_tokens": 2, "completion_tokens": 3, "total_tokens": 5}


@pytest.mark.parametrize("fault", ["missing_first_id", "missing_first_name", "missing_type", "first_arguments", "id_changed", "name_changed", "after_finish", "missing_role", "duplicate_finish", "missing_arguments"])
def test_malformed_stream_lifecycle_is_rejected(fault):
    frames = stream_frames()
    first = frames[1]["choices"][0]["delta"]["tool_calls"][0]
    second = frames[2]["choices"][0]["delta"]["tool_calls"][0]
    if fault == "missing_first_id":
        first.pop("id")
    elif fault == "missing_first_name":
        first["function"].pop("name")
    elif fault == "missing_type":
        first.pop("type")
    elif fault == "first_arguments":
        first["function"]["arguments"] = "{"
    elif fault == "id_changed":
        second["id"] = "different_9"
    elif fault == "name_changed":
        second["function"]["name"] = "different"
    elif fault == "after_finish":
        frames.insert(-1, {"choices": [{"index": 0, "delta": {"content": "late"}, "finish_reason": None}]})
    elif fault == "missing_role":
        frames[0]["choices"][0]["delta"].pop("role")
    elif fault == "duplicate_finish":
        frames.insert(-1, copy.deepcopy(frames[-2]))
    elif fault == "missing_arguments":
        second["function"].pop("arguments")
    reply = parse_reply(200, sse(frames), stream=True)
    assert reply.errors, fault


def test_empty_terminal_finish_reason_is_not_a_success():
    frames = stream_frames()
    frames[-2]["choices"][0]["finish_reason"] = ""
    reply = parse_reply(200, sse(frames), stream=True)
    expect = {"status": 200}
    assert {error.code for error in reply.errors} == {"stream_finish_reason_empty"}
    assert runtime._outcome(reply, expect, assert_reply(reply, expect, []))[0] == "failed"


def test_stream_summary_is_allowed_but_missing_done_is_inconclusive():
    reply = parse_reply(200, sse(stream_frames(), done=False), stream=True)
    assert "stream_done_missing" in {error.code for error in reply.errors}
    assert reply.incomplete
    assert reply.calls[0]["name"] == "get_weather"
    assert not any(error.code == "stream_data_after_finish" for error in reply.errors)


@pytest.mark.parametrize("body", [[], {"choices": []}, completion([]), completion(False), completion(calls={}), completion(calls=[{"function": []}]), completion(usage=[1]), completion(finish=7)])
def test_malformed_success_shape_becomes_a_case_error(body):
    reply = parse_reply(200, json.dumps(body), stream=False)
    assert reply.errors
    assert assert_reply(reply, {"status": 200, "public_turn": True}, [])


def test_assertion_distinguishes_invalid_request_from_server_failure():
    assert assert_reply(Reply(400, '{"error":{"message":"invalid schema"}}'), {"status": 400, "error_object": True}, []) == []
    problems = assert_reply(Reply(500, "crashed"), {"status": 400, "error_object": True}, [])
    assert problems[0]["code"] == "http_status_mismatch"
    assert (problems[0]["expected"], problems[0]["actual"]) == (400, 500)


@pytest.mark.parametrize("status,raw,errors,expected", [
    (401, "", [], "service_invalid"), (403, "", [], "service_invalid"),
    (402, '{"error":{"code":"insufficient_quota"}}', [], "quota_exhausted"),
    (429, "rate limit", [], "rate_limited"), (503, "overloaded", [], "service_unavailable"),
    (None, "", [WireIssue("transport_failed", "ReadTimeout", "transport")], "execution_invalid"),
    (200, "", [WireIssue("transport_failed", "wording may change", "transport")], "execution_invalid"),
    (200, "answer mentions authentication and invalid api key", [], None),
    (400, '{"error":{"message":"unsupported authentication field"}}', [], None),
])
def test_service_failure_classes_do_not_scan_model_text(status, raw, errors, expected):
    assert service_failure(status, raw, errors) == expected


@pytest.fixture
def service(monkeypatch, tmp_path):
    monkeypatch.setenv("TEST_ONLY_KEY", "synthetic-review-secret")
    monkeypatch.setenv("NVST_RESULTS_ROOT", str(tmp_path / "results"))
    return ServiceAccess.from_dict({"model_family": "kimi-k31-pro", "base_url": "http://127.0.0.1:1/v1", "served_model": "kimi-k31-pro", "api_key_env": "TEST_ONLY_KEY", "headers": {}, "think_mode": "opensource"})


def make_case(id="case.one", expect=None):
    return {"id": id, "capability": "protocol", "stage": "validate", "scope": "endpoint", "modes": ["nonstream"],
            "steps": [{"request": {"messages": [{"role": "user", "content": "Hi"}]}, "expect": expect or {"status": 200, "public_turn": True}}],
            "max_output_tokens": 16, "missing_requirements": [], "likely_components": ["api"], "knowledge": [], "source": {}}


def plan(*cases, repeat=1):
    count = sum(len(case["steps"]) * len(case["modes"]) for case in cases) * repeat
    return {"model": "kimi-k31-pro", "contract_authority": {"stream_protocol": "kimi-stream-k31"},
            "repeat": repeat, "request_budget": count, "cases": [{**case, "missing_requirements": []} for case in cases]}


def test_no_implicit_kimi_codec_for_a_plan_missing_its_protocol(service, monkeypatch, tmp_path):
    spec = plan(make_case())
    del spec["contract_authority"]
    monkeypatch.setattr(CapabilityClient, "call", lambda *a, **k: pytest.fail("unexpected HTTP"))
    with pytest.raises(ConfigError) as err:
        run_plan(spec, service, max_requests=1, root=tmp_path)
    assert err.value.code == "contract_unknown"


def test_internal_run_keeps_its_plan_hash_without_claiming_contract_evidence(service, monkeypatch, tmp_path):
    spec = plan(make_case())
    spec["plan_sha256"] = "a" * 64
    monkeypatch.setattr(CapabilityClient, "call", lambda *a, **kw: Reply(200, content="OK", finish_reason="stop"))
    report = run_plan(spec, service, max_requests=1, root=tmp_path)
    assert report["schema_version"] == 1 and report["plan_sha256"] == spec["plan_sha256"]
    assert "contract" not in report and report["items"] == report["official_suites"] == []
    assert json.loads((Path(report["run_dir"]) / report["results"][0]["evidence"]).read_text())["schema_version"] == 1


@pytest.mark.parametrize("reply,status", [(Reply(401, '{"error":{"message":"invalid api key"}}'), "service_invalid"), (Reply(429), "execution_invalid"), (Reply(503), "execution_invalid"), (Reply(None, errors=[WireIssue("transport_failed", "ConnectError", "transport")]), "execution_invalid")])
def test_service_failure_stops_before_later_cases(service, monkeypatch, tmp_path, reply, status):
    calls = []
    def fake_call(self, request, **kwargs):
        calls.append(request)
        return reply
    monkeypatch.setattr(CapabilityClient, "call", fake_call)
    report = run_plan(plan(make_case(), make_case("case.two")), service, max_requests=2, root=tmp_path)
    assert len(calls) == report["actual_requests"] == 1
    assert report["status"] == status
    assert [item["status"] for item in report["results"]] == [status, "not_run"]
    assert Path(report["run_dir"], report["results"][0]["evidence"]).is_file()


def test_invalid_schema_server_crash_is_contract_failure_and_stops(service, monkeypatch, tmp_path):
    monkeypatch.setattr(CapabilityClient, "call", lambda self, request, **kwargs: Reply(500, "crashed"))
    report = run_plan(plan(make_case(expect={"status": 400, "error_object": True}), make_case("later")), service, max_requests=2, root=tmp_path)
    assert report["status"] == "failed"
    assert report["actual_requests"] == 1
    assert report["stop_reason"] == "service_unavailable"


def test_malformed_response_and_oracle_exception_keep_evidence(service, monkeypatch, tmp_path):
    reply = parse_reply(200, json.dumps(completion([])), stream=False)
    monkeypatch.setattr(CapabilityClient, "call", lambda self, request, **kwargs: reply)
    report = run_plan(plan(make_case()), service, max_requests=1, root=tmp_path)
    evidence = json.loads(Path(report["run_dir"], report["results"][0]["evidence"]).read_text())
    assert evidence["response"]["raw"] == reply.raw
    assert report["status"] == "failed"
    def broken_oracle(*args, **kwargs):
        raise RuntimeError("oracle defect")
    monkeypatch.setattr(runtime, "assert_reply", broken_oracle)
    report = run_plan(plan(make_case()), service, max_requests=1, root=tmp_path)
    evidence = json.loads(Path(report["run_dir"], report["results"][0]["evidence"]).read_text())
    assert evidence["response"]["raw"] == reply.raw
    assert report["status"] == "execution_invalid"
    assert report["stop_reason"] == "runner_error"


def test_all_report_representations_redact_echoed_secret(service, monkeypatch, tmp_path):
    key = service.credential()
    reply = parse_reply(200, json.dumps(completion("", calls=[tool_call(name=key)], finish="tool_calls")), stream=False)
    monkeypatch.setattr(CapabilityClient, "call", lambda self, request, **kwargs: reply)
    case = make_case(expect={"status": 200})
    report = run_plan(plan(case), service, max_requests=1, root=tmp_path)
    assert key not in json.dumps(report)
    for file in Path(report["run_dir"]).iterdir():
        assert key not in file.read_text(), file
    assert report["results"][0]["problems"][0]["actual"] == "[REDACTED]"
    assert "tool_name_undeclared" in Path(report["run_dir"], "report.md").read_text()


def test_repeat_usage_comparison_is_local_to_each_repeat(service, monkeypatch, tmp_path):
    case = make_case()
    case["steps"] = [
        {"request": case["steps"][0]["request"], "expect": {"status": 200, "usage": True}},
        {"request": case["steps"][0]["request"], "expect": {"status": 200, "usage": True, "same_prompt_as": 0}},
    ]
    counts = iter([100, 100, 200, 200])
    def fake_call(self, request, **kwargs):
        n = next(counts)
        return parse_reply(200, json.dumps(completion(usage={"prompt_tokens": n, "completion_tokens": 3, "total_tokens": n+3})), stream=False)
    monkeypatch.setattr(CapabilityClient, "call", fake_call)
    report = run_plan(plan(case, repeat=2), service, max_requests=4, root=tmp_path)
    assert report["status"] == "passed"
    assert report["actual_requests"] == 4


def test_truncated_output_is_inconclusive_not_model_failure(service, monkeypatch, tmp_path):
    monkeypatch.setattr(CapabilityClient, "call", lambda self, request, **kwargs: parse_reply(200, json.dumps(completion("partial", finish="length")), stream=False))
    report = run_plan(plan(make_case()), service, max_requests=1, root=tmp_path)
    assert report["status"] == "incomplete"
    assert report["results"][0]["status"] == "inconclusive"


def test_output_cap_allows_intentional_truncation_but_checks_usage(service, monkeypatch, tmp_path):
    case = next(item for item in load_cases() if item["id"] == "工程验收2-02")
    replies = iter([
        parse_reply(200, json.dumps(completion("", finish="length", usage={"prompt_tokens": 2, "completion_tokens": 1, "total_tokens": 3})), stream=False),
        parse_reply(200, json.dumps(completion("", finish="length", usage={"prompt_tokens": 2, "completion_tokens": 2, "total_tokens": 4})), stream=False),
    ])
    monkeypatch.setattr(CapabilityClient, "call", lambda self, request, **kwargs: next(replies))
    first = run_plan(plan(case), service, max_requests=1, root=tmp_path)
    second = run_plan(plan(case), service, max_requests=1, root=tmp_path)
    assert first["status"] == "passed"
    assert second["status"] == "failed"
    assert "completion_cap_exceeded" in {p["code"] for p in second["results"][0]["problems"]}


def test_token_wire_parameter_is_exclusive_and_invalid_value_is_local(tmp_path, service, monkeypatch):
    step = {"request": {"messages": [{"role": "user", "content": "Hi"}]}}
    monkeypatch.setenv("NVST_TOKEN_PARAM", "max_completion_tokens")
    wire = materialize_step(step, {"max_output_tokens": 1}, service, "nonstream", tmp_path)
    assert wire["max_completion_tokens"] == 1
    assert "max_tokens" not in wire
    monkeypatch.setenv("NVST_TOKEN_PARAM", "invalid")
    with pytest.raises(ConfigError, match="max_tokens or max_completion_tokens"):
        run_plan(plan(make_case()), service, max_requests=1, root=tmp_path)


def test_budget_mismatch_and_invalid_timeout_send_nothing(service, monkeypatch, tmp_path):
    def must_not_call(*args, **kwargs):
        pytest.fail("traffic before preflight")
    monkeypatch.setattr(CapabilityClient, "call", must_not_call)
    bad_plan = plan(make_case(), repeat=2)
    bad_plan["request_budget"] = 1
    with pytest.raises(ConfigError, match="differs from executable"):
        run_plan(bad_plan, service, max_requests=1, root=tmp_path)
    original_steps = runtime.iter_case_steps
    def bounded_steps(case, repeat):
        assert repeat == 1, "budget preflight must not expand repeat waves"
        return original_steps(case, repeat)
    monkeypatch.setattr(runtime, "iter_case_steps", bounded_steps)
    with pytest.raises(ConfigError, match="ceiling"):
        run_plan(plan(make_case(), repeat=10**8), service, max_requests=1, root=tmp_path)
    with pytest.raises(ConfigError, match="finite and positive"):
        run_plan(plan(make_case()), service, max_requests=1, timeout=float("nan"), root=tmp_path)
    assert not (tmp_path / "results").exists()


@pytest.mark.parametrize("options", [None, {}, {"include_usage": False}, {"include_internal_content": True}])
def test_fixture_preserves_non_runner_fields_and_stream_options(tmp_path, service, options):
    request = {"messages": [{"role": "user", "content": "Hi"}], "temperature": 0.6, "top_p": 0.95,
               "parallel_tool_calls": False}
    if options is not None:
        request["stream_options"] = options
    path = tmp_path / "request.json"
    path.write_text(json.dumps(request, indent=2))
    wire = materialize_step({"request_fixture": path.name}, {"max_output_tokens": 16}, service, "stream", tmp_path)
    assert {key: wire[key] for key in request} == request
    assert wire["stream_options"] == ({"include_usage": True} if options is None else options)
    assert set(wire) - set(request) - {"stream_options"} == {"model", "stream", "max_tokens"}


@pytest.mark.parametrize("text", ["before\u2028after", "before\u2029after", "before\u0085after"])
@pytest.mark.parametrize("separator", ["\n", "\r", "\r\n"])
def test_sse_only_splits_protocol_newlines_not_unicode(text, separator):
    frames = [{"choices": [{"index": 0, "delta": {"role": "assistant", "content": text}, "finish_reason": None}]},
              {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}]
    raw = sse(frames).replace("\\u2028", "\u2028").replace("\\u2029", "\u2029").replace("\\u0085", "\u0085").replace("\n", separator)
    reply = parse_reply(200, raw, stream=True)
    assert reply.content == text
    assert not reply.errors


@pytest.mark.parametrize("arguments", ["null", "[]", "true", "7", '"string"'])
def test_generated_tool_arguments_require_objects(arguments):
    reply = parse_reply(200, json.dumps(completion(calls=[tool_call(arguments=arguments)], finish="tool_calls")), stream=False)
    assert "arguments_object_required" in {p["code"] for p in assert_reply(reply, {"status": 200}, [])}


def test_illegal_finish_envelope_and_truncation_preserve_known_protocol_failure():
    reply = parse_reply(200, json.dumps(completion("{}", finish="bogus")), stream=False)
    assert "finish_reason_invalid" in {p["code"] for p in assert_reply(reply, {"status": 200}, [])}
    body = completion("OK")
    del body["id"]
    assert parse_reply(200, json.dumps(body), stream=False).errors
    broken = parse_reply(200, json.dumps(completion([], finish="length")), stream=False)
    problems = assert_reply(broken, {"status": 200}, [])
    assert runtime._outcome(broken, {"status": 200}, problems)[0] == "failed"


def test_incomplete_generation_does_not_hide_observed_marker_or_disabled_reasoning():
    value = completion("<|close|>message<|sep|>", finish="length")
    value["choices"][0]["message"]["reasoning_content"] = "leaked"
    reply = parse_reply(200, json.dumps(value), stream=False)
    expect = {"status": 200, "reasoning": False, "no_marker_leak": True}
    problems = assert_reply(reply, expect, [])
    assert {"marker_leaked", "reasoning_presence_mismatch"} <= {p["code"] for p in problems}
    assert runtime._outcome(reply, expect, problems)[0] == "failed"
    filtered = parse_reply(200, json.dumps(completion("", finish="content_filter")), stream=False)
    problems = assert_reply(filtered, {"status": 200, "public_turn": True}, [])
    assert runtime._outcome(filtered, {"status": 200}, problems)[0] == "inconclusive"


def test_wire_issue_wording_does_not_change_classification():
    for message in ("missing DONE marker", "SSE ended without final sentinel"):
        reply = Reply(200, content="OK", finish_reason="stop", incomplete=True,
                      errors=[WireIssue("stream_done_missing", message, "incomplete")])
        problems = assert_reply(reply, {"status": 200}, [])
        assert runtime._outcome(reply, {"status": 200}, problems)[0] == "inconclusive"
        assert problems[0]["code"] == "response_incomplete"


def test_canonical_thinking_materializes_dialect_but_raw_conflicts_are_preserved(tmp_path, service):
    from dataclasses import replace
    step = {"request": {"messages": [{"role": "user", "content": "OK"}]}, "thinking": False}
    assert materialize_step(step, {"max_output_tokens": 64}, service, "nonstream", tmp_path)["reasoning_effort"] == "none"
    wire = materialize_step(step, {"max_output_tokens": 64}, replace(service, think_mode="kimi"), "nonstream", tmp_path)
    assert wire["thinking"] == {"type": "disabled"} and "reasoning_effort" not in wire
    raw = {"request": {**step["request"], "thinking": {"type": "enabled", "effort": "low"}, "reasoning_effort": "max"}}
    assert materialize_step(raw, {"max_output_tokens": 64}, service, "nonstream", tmp_path)["reasoning_effort"] == "max"
    with pytest.raises(ConfigError):
        materialize_step({**raw, "thinking": False}, {"max_output_tokens": 64}, service, "nonstream", tmp_path)


def test_any_of_accepts_either_official_outcome_for_n_greater_than_one():
    """P0.16 lets a vendor reject n>1 or serve every candidate; both must pass."""
    expect = {"any_of": [{"status": 400, "error_object": True},
                         {"status": 200, "multi_candidate": {"n": 2}}]}
    rejected = parse_reply(400, json.dumps({"error": {"message": "n must be 1"}}), stream=False)
    assert assert_reply(rejected, expect, [], request={"messages": [], "n": 2}) == []
    assert rejected.matched_alternative == 0


def test_any_of_accepts_a_conforming_multi_candidate_reply():
    body = {"id": "chatcmpl-" + "a" * 24, "object": "chat.completion", "created": 0, "model": "m",
            "choices": [{"index": index, "message": {"role": "assistant", "content": f"c{index}"},
                         "finish_reason": "stop"} for index in range(2)], "usage": {"prompt_tokens": 1, "completion_tokens": 2, "total_tokens": 3}}
    reply = parse_reply(200, json.dumps(body), stream=False, n=2)
    expect = {"any_of": [{"status": 400, "error_object": True},
                         {"status": 200, "multi_candidate": {"n": 2}}]}
    assert assert_reply(reply, expect, [], request={"messages": [], "n": 2}) == []
    assert reply.matched_alternative == 1


def test_any_of_reports_the_closest_branch_instead_of_a_bare_mismatch():
    """One candidate short is a real violation, and the report must say which."""
    body = {"id": "chatcmpl-" + "a" * 24, "object": "chat.completion", "created": 0, "model": "m",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": "only"},
                         "finish_reason": "stop"}], "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}}
    reply = parse_reply(200, json.dumps(body), stream=False, n=2)
    expect = {"any_of": [{"status": 400, "error_object": True},
                         {"status": 200, "multi_candidate": {"n": 2}}]}
    codes = {problem["code"] for problem in assert_reply(reply, expect, [], request={"messages": [], "n": 2})}
    assert "alternative_none_matched" in codes
    assert "response_invalid" in codes
    assert reply.matched_alternative is None


def test_stream_multi_candidate_index_is_not_pinned_to_zero():
    """A frame may carry candidate 1; only the requested range is legal."""
    frames = [{"choices": [{"index": 0, "delta": {"role": "assistant", "content": "a"}, "finish_reason": None}]},
              {"choices": [{"index": 1, "delta": {"role": "assistant", "content": "b"}, "finish_reason": None}]},
              {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
              {"choices": [{"index": 1, "delta": {}, "finish_reason": "stop"}]}]
    raw = "".join("data: " + json.dumps({"id": "x", "model": "m", "object": "chat.completion.chunk",
                                          "created": 0, **frame}) + "\n\n" for frame in frames) + "data: [DONE]\n\n"
    reply = parse_reply(200, raw, stream=True, n=2)
    assert reply.errors == []
    assert sorted(reply.alternatives) == [0, 1]
    assert assert_reply(reply, {"status": 200, "multi_candidate": {"n": 2}}, [],
                        request={"messages": [], "n": 2, "stream": True}) == []


def test_stream_index_above_requested_n_is_still_invalid():
    frames = [{"choices": [{"index": 2, "delta": {"role": "assistant", "content": "c"}, "finish_reason": "stop"}]}]
    raw = "".join("data: " + json.dumps({"id": "x", "model": "m", "object": "chat.completion.chunk",
                                          "created": 0, **frame}) + "\n\n" for frame in frames) + "data: [DONE]\n\n"
    reply = parse_reply(200, raw, stream=True, n=2)
    # An out-of-range index leaves no candidate to finish, so the empty-stream
    # and missing-DONE diagnostics follow. The index error must still lead.
    assert [error.code for error in reply.errors][0] == "choice_index_invalid"
    assert "choice_index_invalid" in {error.code for error in reply.errors}


@pytest.mark.parametrize("policy,reasoning,count,content,status,code", [
    ("pending_channel_prefix", "r", 1, "", "inconclusive", "generation_cap_unconfirmed"),
    ("generated", "r", 1, "", "failed", "completion_cap_exceeded"),
    ("pending_channel_prefix", "r", 2, "", "failed", "completion_cap_exceeded"),
    ("pending_channel_prefix", "r", 1, "public", "failed", "completion_cap_exceeded"),
    ("pending_channel_prefix", "", 1, "", "failed", "completion_cap_exceeded"),
])
def test_usage_prefix_requires_positive_evidence(policy, reasoning, count, content, status, code):
    response = completion(content, finish="length", usage={
        "prompt_tokens": 91, "completion_tokens": 4, "total_tokens": 95,
        "completion_tokens_details": {"reasoning_tokens": count}})
    response["choices"][0]["message"]["reasoning_content"] = reasoning
    reply = parse_reply(200, json.dumps(response), stream=False)
    expect = {"status": 200, "usage": True, "max_completion_tokens": 1,
              "allow_truncation": True, "completion_accounting": policy}
    issues = assert_reply(reply, expect, [])
    assert [p["code"] for p in issues] == [code]
    assert runtime._outcome(reply, expect, issues) == (status, None)
    assert reply.usage["completion_tokens"] == 4


def test_default_limit_is_partial_even_when_both_probes_succeed():
    from novita_self_test.item_rollup import item_verdict
    from novita_self_test.requirements import load_documents
    item = next(it for d in load_documents("kimi-k31-pro") for it in d["items"] if it["id"] == "工程验收2")
    rows = {w: [{"status": "passed"}] for w in item["witnesses"]}
    assert item["mandatory"]
    assert item_verdict(item, rows, set(rows))["verdict"] == "partial"


def test_stream_multi_candidate_summary_after_both_finishes():
    def part(index, delta, finish=None):
        return {"choices": [{"index": index, "delta": delta, "finish_reason": finish}]}

    step = next(c for c in load_cases() if c["id"] == "工程验收29-01")["steps"][0]
    request = {**step["request"], "stream": True}
    frames = [part(i, {"role": "assistant", "content": "OK"}) for i in (0, 1)]
    frames += [part(i, {}, "stop") for i in (0, 1)]
    summary = {"choices": [], "usage": {"prompt_tokens": 2, "completion_tokens": 2, "total_tokens": 4}}

    def issues(events):
        r = parse_reply(200, sse(events), stream=True, headers={"content-type":"text/event-stream"}, n=2)
        return assert_reply(r, step["expect"], [], request=request)

    assert not issues([*frames, summary])
    assert issues([*frames[:-1], summary, frames[-1]])
    assert issues(frames)
    assert issues([frames[0], frames[2], summary])
