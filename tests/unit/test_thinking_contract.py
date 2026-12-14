"""K3.1 vendor wire shapes, observable oracles, and evidence limits."""
import json
from pathlib import Path

import pytest

from novita_self_test.capability_runtime import Reply, _outcome, assert_reply, parse_reply
from novita_self_test.case_catalog import load_cases
from novita_self_test.case_semantics import validate_step
from novita_self_test.config import ConfigError, ServiceAccess
from novita_self_test.item_rollup import item_summary
from novita_self_test.report_comparison import item_delta
from novita_self_test.request_preparation import materialize_step
from novita_self_test.requirements import load_documents

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def cases():
    return {c["id"]: c for c in load_cases()}


def wire(cases, name, index=0, dialect="kimi"):
    service = ServiceAccess.from_dict({"model_family": "kimi-k31-pro", "served_model": "moonshotai/Kimi-K3.1-Pro",
        "base_url": "http://127.0.0.1:9/v1", "api_key_env": "UNUSED", "think_mode": dialect, "headers": {}})
    case = cases[name]
    return materialize_step(case["steps"][index], case, service, case["modes"][0], ROOT)


def expectation(cases, name, index=0):
    return cases[name]["steps"][index]["expect"]


def reply(content="OK", *, tokens=160, reasoning="example", counted=1, finish="stop"):
    usage = {"prompt_tokens": tokens, "completion_tokens": 4, "total_tokens": tokens + 4,
             "completion_tokens_details": {"reasoning_tokens": counted}, "prompt_tokens_details": {"cached_tokens": 0}}
    return Reply(200, content=content, reasoning=reasoning, usage=usage, finish_reason=finish)


def verdict(response, expect, previous=()):
    problems = assert_reply(response, expect, list(previous))
    return _outcome(response, expect, problems)[0], {p["code"] for p in problems}


@pytest.mark.parametrize("dialect", ["kimi", "opensource"])
def test_medium_rejection_exercises_only_the_official_field(cases, dialect):
    req = wire(cases, "共享-sample-01", dialect=dialect)
    assert req["thinking"] == {"type": "enabled", "keep": "all", "effort": "medium"}
    assert "reasoning_effort" not in req and req["temperature"] == 1


def test_default_omission_is_real_on_the_wire(cases):
    default = wire(cases, "共享-validate-01")
    assert not {"thinking", "reasoning_effort", "temperature", "top_p", "n"} & default.keys()
    assert wire(cases, "共享-sample-04")["thinking"] == {"type": "enabled"}
    assert wire(cases, "共享-sample-05")["thinking"] == {"keep": "all"}


@pytest.mark.parametrize("dialect", ["kimi", "opensource"])
def test_official_controls_are_never_compiled_as_compatibility_aliases(cases, dialect):
    for case_id, tier in [("共享-sample-06", "low"), ("共享-sample-07", "high"), ("共享-sample-10", "max")]:
        req = wire(cases, case_id, dialect=dialect)
        assert req["thinking"]["type"] == "enabled" and req["thinking"]["effort"] == tier
        assert "reasoning_effort" not in req and req["temperature"] == 1
        assert cases[case_id]["modes"] == ["nonstream", "stream"]
    for case_id, keep in [("共享-sample-08", "all"), ("共享-sample-09", "none"), ("工程验收11-01", None)]:
        req = wire(cases, case_id, dialect=dialect)
        assert req["thinking"]["type"] == "disabled" and req["temperature"] == 0.6
        assert "reasoning_effort" not in req and req["thinking"].get("keep") == keep
        if keep:
            assert req["thinking"]["effort"] == "high"


def test_conflicts_and_fallback_keep_both_directions(cases):
    for i, (inner, outer) in enumerate([("low", "high"), ("high", "low")]):
        req = wire(cases, "工程验收58-01", i)
        assert req["thinking"]["effort"] == inner and req["reasoning_effort"] == outer
        fallback = wire(cases, "工程验收58-02", i)
        assert fallback["thinking"] == {"type": "enabled", "keep": "all"}
        assert fallback["reasoning_effort"] == inner


def test_keep_cases_have_history_and_distinct_wire_shapes(cases):
    for name, keep in [("共享-normalize-02", "all"), ("工程验收59-01", "interleaved"), ("工程验收59-02", None)]:
        req = wire(cases, name)
        assert any(m.get("reasoning_content") for m in req["messages"])
        if keep is None:
            assert "keep" not in req["thinking"]
        else:
            assert req["thinking"]["keep"] == keep


def test_history_delta_and_default_parity_are_separate_checks(cases):
    name = "工程验收59-03"
    stripped, kept, implicit = [wire(cases, name, i) for i in range(3)]
    assert kept["thinking"]["keep"] == "all" and "keep" not in implicit["thinking"]
    assert kept["messages"] == implicit["messages"]
    assert kept["messages"][1].pop("reasoning_content")
    assert stripped == kept
    shorter, full = (reply(tokens=n, finish="length") for n in (20, 40))
    delta, parity = [expectation(cases, name, i) for i in (1, 2)]
    assert verdict(full, delta, [shorter]) == ("passed", set())
    assert "prompt_delta_mismatch" in verdict(shorter, delta, [shorter])[1]
    assert verdict(full, parity, [shorter, full]) == ("passed", set())
    assert "prompt_parity_mismatch" in verdict(shorter, parity, [shorter, full])[1]


@pytest.mark.parametrize("raw", [{"enable_thinking": False}, {"reasoning_effort": "none"},
    {"chat_template_kwargs": {"thinking": False}}, {"chat_template_kwargs": {"enable_thinking": False}},
    {"chat_template_kwargs": {"keep": "interleaved"}}])
def test_dialect_compiler_cannot_silently_add_a_conflict(raw):
    with pytest.raises(ConfigError, match="canonical thinking"):
        validate_step({"thinking": True, "effort": "low", "expect": {"status": 200}}, raw)


def test_oracle_fields_can_only_be_used_on_the_applicable_status():
    for expect in ({"status": 400, "error_parameter": "temperature"},
                   {"status": 200, "error_object": True, "error_parameter": "temperature"},
                   {"status": 400, "content_numbers": ["42"]},
                   {"status": 200, "prompt_tokens_max_extra": 3}):
        with pytest.raises(ConfigError):
            validate_step({"expect": expect}, {})


def test_official_preserve_probe_uses_exact_defaults(cases, monkeypatch):
    monkeypatch.delenv("KVV_TOKEN_PARAM", raising=False)
    monkeypatch.delenv("NVST_TOKEN_PARAM", raising=False)
    req = wire(cases, "共享-render-01")
    assert req["thinking"] == {"type": "enabled", "keep": "all"}
    assert "reasoning_effort" not in req and req["max_tokens"] == 10240
    assert [m["role"] for m in req["messages"]] == ["user", "assistant", "user"]
    monkeypatch.setenv("NVST_TOKEN_PARAM", "max_completion_tokens")
    assert wire(cases, "共享-render-01") == req
    assert "max_completion_tokens" in wire(cases, "共享-sample-02")
    with pytest.raises(ConfigError, match="pin and omit"):
        validate_step({"expect": {"status": 200}, "omit_token_parameter": True, "token_parameter": "max_tokens"}, {})


@pytest.mark.parametrize("content", ["no numbers", "473,921,235", "1473 921 235 215 222",
                                     "473 921 235 215 222 99", "473 921 235 215 223"])
def test_preserve_requires_exact_numbers_in_public_content(cases, content):
    exp = expectation(cases, "共享-render-01")
    status, codes = verdict(reply(content, reasoning="473, 921, 235, 215, 222"), exp)
    assert status == "failed" and "content_numbers_mismatch" in codes


def test_preserve_tokens_and_truncation_are_independent(cases):
    exp = expectation(cases, "共享-render-01")
    answer = "这五个数是 473、921、235、215、222。"
    assert verdict(reply(answer), exp) == ("passed", set())
    assert "prompt_tokens_mismatch" in verdict(reply(answer, tokens=159), exp)[1]
    assert "prompt_tokens_mismatch" in verdict(reply(answer, tokens=161), exp)[1]
    assert verdict(reply("473", finish="length"), exp)[0] == "inconclusive"


@pytest.mark.parametrize("name,step,tier,base", [
    ("工程验收3-01", 0, "max", 91), ("工程验收58-03", 0, "low", 104),
    ("工程验收58-03", 1, "high", 104), ("工程验收58-03", 2, "max", 103),
])
def test_vendor_token_self_test_allows_only_the_published_one_sided_range(cases, name, step, tier, base):
    exp = expectation(cases, name, step)
    assert cases[name]["modes"] == ["stream"]
    req = wire(cases, name, step)
    assert req["reasoning_effort"] == tier and "thinking" not in req
    for delta in (-1, 0, 1, 2, 3, 4):
        grade, codes = verdict(reply(tokens=base + delta, finish="length"), exp)
        if 0 <= delta <= 3:
            assert grade == "passed"
        else:
            assert grade == "failed" and "prompt_tokens_mismatch" in codes


@pytest.mark.parametrize("name,param", [("共享-sample-01", "thinking.effort"), ("工程验收1-01", "temperature")])
def test_rejection_must_be_about_the_selected_parameter(cases, name, param):
    exp = expectation(cases, name)
    def check(**error):
        return verdict(Reply(400, json.dumps({"error": error})), exp)
    assert check(param=param, message="invalid") == ("passed", set())
    assert check(message=f"{param} unsupported") == ("passed", set())
    assert check(param="other", message=f"invalid {param}")[0] == "inconclusive"
    assert check(message="invalid request body")[0] == "inconclusive"
    if param == "thinking.effort":
        assert check(message="temperature must be 1")[0] == "inconclusive"
        assert check(message="unknown reasoning_effort")[0] == "inconclusive"
    assert verdict(Reply(400, "bad"), exp)[0] == "failed"
    assert verdict(Reply(401, "bad"), exp)[0] == "service_invalid"


@pytest.mark.parametrize("value", [None, False, "0", -1, 3])
def test_hidden_reasoning_or_missing_counter_cannot_pass_disabled(cases, value):
    exp = expectation(cases, "共享-sample-02")
    assert verdict(reply(reasoning="", counted=value), exp)[0] == "failed"
    assert verdict(reply(reasoning="", counted=0), exp)[0] == "passed"


def test_earlier_positive_count_cannot_be_erased_by_a_final_zero(cases):
    result = reply(reasoning="", counted=0)
    result.chunks = [{"choices": [{"usage": reply(counted=1).usage}]}, {"usage": result.usage}]
    assert "reasoning_disabled_ineffective" in verdict(result, expectation(cases, "共享-sample-08"))[1]


@pytest.mark.parametrize("value,code", [(2, "reasoning_disabled_ineffective"), (None, "usage_details_invalid"),
                                         ("0", "usage_details_invalid")])
def test_top_level_zero_cannot_mask_choice_usage(cases, value, code):
    frame = {"id": "chatcmpl-usage", "object": "chat.completion", "model": "fake", "created": 0,
             "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "OK"},
                          "usage": reply(counted=value).usage}], "usage": reply(counted=0).usage}
    response = parse_reply(200, json.dumps(frame), stream=False)
    assert code in verdict(response, expectation(cases, "共享-sample-02"))[1]


def test_malformed_sse_is_a_protocol_failure_even_when_checking_usage(cases):
    result = parse_reply(200, 'data: {"choices":null}\n\ndata: [DONE]\n\n', stream=True)
    assert "response_invalid" in verdict(result, expectation(cases, "共享-sample-08"))[1]


@pytest.mark.parametrize("stream", [False, True])
def test_reasoning_alias_is_not_evidence_of_disabled_thinking(cases, stream):
    def frame(body, finish=None):
        return {"id": "chatcmpl-test", "object": "chat.completion.chunk" if stream else "chat.completion",
                "model": "fake", "created": 0,
                "choices": [{"index": 0, "delta" if stream else "message": body, "finish_reason": finish}]}
    if stream:
        events = [frame({"role": "assistant"}), frame({"reasoning": "leak"}), frame({"content": "OK"}), frame({}, "stop")]
        data = "".join(f"data: {json.dumps(e)}\n\n" for e in events) + "data: [DONE]\n\n"
    else:
        data = json.dumps(frame({"role": "assistant", "content": "OK", "reasoning": "leak"}, "stop"))
    r = parse_reply(200, data, stream=stream)
    r.usage = reply(counted=0).usage
    assert "reasoning_presence_mismatch" in verdict(r, expectation(cases, "共享-sample-02"))[1]


def test_observation_cannot_certify_or_fix_a_required_item():
    doc = {"document": {"source": "test", "revision": "1"}, "items": [
        {"id": "r", "entry": "wire", "coverage": "wired", "mandatory": True, "group": "feature", "witnesses": ["c"]}]}
    result = item_summary([doc], [{"id": "c"}], [{"id": "c", "status": "observed"}])
    assert result["items"][0]["verdict"] == "observed"
    assert result["gate"]["status"] == "incomplete" and result["gate"]["gaps"] == ["r"]
    before = {"items": [{"id": "r", "verdict": "failed"}]}
    assert item_delta(before, result)[0]["transition"] == "changed_evidence"
    assert item_delta(result, before)[0]["transition"] == "regressed"


def test_wire_coverage_does_not_claim_unobservable_controls():
    docs = load_documents("kimi-k31-pro")
    rows = {i["id"]: i for d in docs for i in d["items"]}
    for n in (1, 9, 10, 11, 58, 59):
        row = rows[f"工程验收{n}"]
        assert row["mandatory"] and row["coverage"] == "partial" and row["notes"]
