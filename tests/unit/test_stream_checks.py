"""Synthetic wire fixtures for scoped stream checks; no transport or model calls."""

from __future__ import annotations

import json
from typing import Any

import pytest

from novita_self_test.capability_runtime import _outcome, assert_reply, parse_reply
from novita_self_test.case_catalog import load_cases, read_request
from novita_self_test.config import workspace_root
from novita_self_test.stream_checks import _argument_fragment


@pytest.fixture(scope="module")
def steps():
    return {case["id"]: case["steps"] for case in load_cases() if "stream_checks" in case["steps"][0]["expect"]}


def frame(delta, finish=None, **fields) -> dict[str, Any]:
    return {"choices": [{"index": 0, "delta": delta, "finish_reason": finish, **fields}]}


def text_frames():
    return [frame({"role": "assistant", "content": None}), frame({"content": "Focaccia"}), frame({}, "stop")]


def tool_frame(index, name, call_id):
    return frame({"tool_calls": [{"index": index, "id": call_id, "type": "function",
                                   "function": {"name": name, "arguments": ""}}]})


def args_frame(index, value):
    return frame({"tool_calls": [{"index": index, "function": {"arguments": value}}]})


def tool_frames(index=0, name="lookup_route", call_id="opaque-a"):
    return [tool_frame(index, name, call_id), args_frame(index, '{"route":'), args_frame(index, '"T3"}')]


def verdict(step, frames, *, done=True):
    request = {**read_request(step, workspace_root()), "stream": True}
    # Mirror materialize_step so the thinking-mode prefix oracle sees the same
    # wired signal the endpoint would receive.
    if "thinking" in step:
        request["reasoning_effort"] = step.get("effort") if step["thinking"] else "none"
    expect = {**step["expect"]}
    if request.get("tool_choice") == "required":
        expect["tools"] = "required"
    raw = "".join("data: " + json.dumps({"id": "synthetic", "model": "local", "object": "chat.completion.chunk",
                                           "created": 0, **chunk}) + "\n\n" for chunk in frames)
    reply = parse_reply(200, raw + ("data: [DONE]\n\n" if done else ""), stream=True)
    problems = assert_reply(reply, expect, [], request=request)
    return _outcome(reply, expect, problems)[0], problems


def check(step, frames, *, done=True):
    status, problems = verdict(step, frames, done=done)
    return status, {problem["code"] for problem in problems}


@pytest.mark.parametrize("value,expected", [("", "passed"), ("text", "passed"), (None, "failed"), (7, "failed")])
def test_thinking_p0_requires_a_nonnull_string_even_when_empty(steps, value, expected):
    first, content, finish = text_frames()
    events = [first, frame({"reasoning_content": value}), content, finish]
    assert check(steps["工程验收25-01"][0], events)[0] == expected


def test_thinking_p0_and_p1_use_separate_evidence(steps):
    p0 = steps["工程验收25-01"][0]
    p1 = steps["工程验收38-01"][0]
    first, content, finish = text_frames()
    reason = frame({"reasoning_content": "text"})
    close = frame({"reasoning_content": ""})
    assert check(p0, [first, content, finish])[0] == "failed"
    assert check(p0, [first, close, content, finish])[0] == "passed"
    assert check(p1, [first, close, content, finish])[0] == "failed"
    assert check(p1, [first, reason, close, content, finish]) == ("passed", set())
    for middle in ([close, reason, close], [reason, close, close], [content, reason, close],
                   [reason, close, frame({"reasoning_content": None})], [reason, content, close]):
        assert check(p1, [first, *middle, content, finish])[0] == "failed"
    assert "stream_channel_keys_overlap" in check(p0, [
        first, frame({"reasoning_content": "", "content": None}), content, finish])[1]
    assert check(p1, [first, reason, frame({}, "length")])[0] == "inconclusive"


@pytest.mark.parametrize(("delta", "code"), [
    ({}, "stream_first_content"), ({"content": "early"}, "stream_first_content"),
    ({"content": "", "tool_calls": None}, "stream_first_tool_calls"),
    ({"content": None, "tool_calls": []}, "stream_first_tool_calls"),
    ({"content": ""}, None), ({"content": None}, None),
])
def test_first_frame_checks_key_presence_independently(steps, delta, code):
    frames = [frame({"role": "assistant", **delta}), *tool_frames(name="fetch_entry"), frame({}, "tool_calls")]
    assert check(steps["共享-assemble-03"][0], frames) == (("failed", {code}) if code else ("passed", set()))


def test_first_frame_rejects_actual_tool_header(steps):
    frames = tool_frames(name="fetch_entry") + [frame({}, "tool_calls")]
    frames[0]["choices"][0]["delta"].update(role="assistant", content="")
    assert check(steps["共享-assemble-03"][0], frames) == ("failed", {"stream_first_tool_calls"})


@pytest.mark.parametrize("where", ["within", "between", "after"])
@pytest.mark.parametrize("content", ["", "extra text", None])
def test_independent_content_after_tools_fails(steps, where, content):
    first, second = tool_frames(), tool_frames(index=1, call_id="opaque-b")
    frames = [*text_frames()[:2], *first, *second, frame({}, "tool_calls")]
    offset = {"within": 3, "between": 5, "after": 8}[where]
    frames.insert(offset, frame({"content": content}))
    assert check(steps["工程验收50-01"][0], frames) == ("failed", {"stream_content_after_tools"})


def test_order_probe_allows_prior_text_and_does_not_check_companion_keys(steps):
    first, second = tool_frames(), tool_frames(index=1, call_id="opaque-b")
    second[0]["choices"][0]["delta"]["content"] = ""
    frames = [*text_frames()[:2], *first, *second, frame({}, "tool_calls")]
    assert check(steps["工程验收50-01"][0], frames) == ("passed", set())


@pytest.fixture
def swatch_frames():
    return [
        frame({"role": "assistant", "content": ""}),
        frame({"reasoning_content": "Two samples"}),
        frame({"content": "Checking the samples."}),
        frame({}),
        tool_frame(0, "lookup_swatch", "swatch-first"),
        args_frame(0, '{"sample":"M4"}'),
        tool_frame(1, "lookup_swatch", "swatch-second"),
        args_frame(1, '{"sample":"V8"}'),
        frame({}, "tool_calls"),
    ]


def test_channel_exclusivity_accepts_separate_channels_and_does_not_check_order(steps, swatch_frames):
    step = steps["共享-assemble-01"][0]
    assert check(step, swatch_frames) == ("passed", set())
    swatch_frames.insert(-1, frame({"content": ""}))
    assert check(step, swatch_frames) == ("passed", set())


@pytest.mark.parametrize(("frame_index", "extra"), [
    (6, {"content": ""}), (6, {"content": None}),
    (1, {"content": ""}), (2, {"reasoning_content": None}),
    (0, {"reasoning_content": "", "tool_calls": []}),
])
def test_channel_exclusivity_rejects_companion_keys_even_for_placeholders(steps, swatch_frames, frame_index, extra):
    swatch_frames[frame_index]["choices"][0]["delta"].update(extra)
    step = steps["共享-assemble-01"][0]
    assert check(step, swatch_frames) == ("failed", {"stream_channel_keys_overlap"})
    assert check(step, swatch_frames[:-1], done=False) == ("failed", {"response_incomplete", "stream_channel_keys_overlap"})


def test_channel_exclusivity_requires_an_actual_tool_call(steps):
    opening, text, finish = text_frames()
    frames = [opening, frame({"reasoning_content": "Checking"}), text, frame({"tool_calls": []}), finish]
    assert check(steps["共享-assemble-01"][0], frames) == ("failed", {"tool_call_missing"})


def test_opening_probe_and_tool_phase_probe_do_not_enable_each_other(steps):
    opening = frame({"role": "assistant", "content": "", "tool_calls": None})
    body = [*tool_frames(), *tool_frames(index=1, call_id="opaque-b")]
    finish = frame({}, "tool_calls")
    assert check(steps["工程验收50-01"][0], [opening, *body, finish]) == ("passed", set())
    assert check(steps["共享-assemble-03"][0], [text_frames()[0], *body, frame({"content": ""}), finish]) == ("passed", set())


def test_two_tool_probe_does_not_pass_without_tools(steps):
    step = steps["工程验收50-01"][0]
    assert check(step, text_frames()) == ("failed", {"tool_call_missing"})
    frames = [text_frames()[0], *tool_frames(), frame({}, "tool_calls")]
    assert check(step, frames) == ("inconclusive", {"stream_scenario_unobserved"})
    frames.insert(-1, frame({"content": ""}))  # Directly observed fault beats missing scenario evidence.
    assert check(step, frames, done=False) == ("failed", {"response_incomplete", "stream_content_after_tools"})
    assert check(step, frames[:-1], done=False) == ("failed", {"response_incomplete", "stream_content_after_tools"})


def test_two_tools_start_in_distinct_frames_to_test_the_gap(steps):
    first, second = tool_frames(), tool_frames(index=1, call_id="opaque-b")
    first[0]["choices"][0]["delta"]["tool_calls"].extend(second[0]["choices"][0]["delta"]["tool_calls"])
    frames = [text_frames()[0], *first, *second[1:], frame({}, "tool_calls")]
    assert check(steps["工程验收50-01"][0], frames) == ("inconclusive", {"stream_scenario_unobserved"})


@pytest.mark.parametrize("shape", ["split", "buffered", "same_frame", "short", "no_tool"])
def test_argument_incrementality_counts_distinct_nonempty_frames(steps, shape):
    start, finish = text_frames()[0], frame({}, "tool_calls")
    step = steps["工程验收49-01"][0]
    if shape == "no_tool":
        assert check(step, text_frames()) == ("failed", {"tool_call_missing"})
        return
    body = json.dumps({"label": "local sample " * (2 if shape == "short" else 40)})
    frames = [start, tool_frame(0, "draft_label", "sample"), args_frame(0, "")]
    segments = [args_frame(0, body[:60]), args_frame(0, body[60:])]
    if shape == "same_frame":
        segments[0]["choices"][0]["delta"]["tool_calls"].extend(segments.pop()["choices"][0]["delta"]["tool_calls"])
    frames.extend([args_frame(0, body)] if shape in {"buffered", "short"} else segments)
    want = ("passed", set()) if shape == "split" else ("inconclusive", {"stream_scenario_unobserved"}) if shape == "short" else ("failed", {"stream_tool_arguments_buffered"})
    assert check(step, [*frames, finish]) == want


def test_argument_fragment_counts_whitespace_inside_strings_across_escape_boundaries():
    fragments = (' {"label": "letter \\', '"', "  ", 'A"}', " \t\r\n")
    assert json.loads("".join(fragments)) == {"label": 'letter "  A'}
    state = (False, False)
    payload = []
    for text in fragments:
        state, payload_chars = _argument_fragment(text, state)
        payload.append(payload_chars)
    assert payload == [18, 1, 2, 3, 0]
    assert state == (False, False)


@pytest.mark.parametrize(("offset", "want"), [
    (0, ("passed", set())), (-1, ("inconclusive", {"stream_scenario_unobserved"})),
], ids=["at-payload-floor", "below-payload-floor"])
def test_argument_increments_preserve_whitespace_in_json_values(steps, offset, want):
    original = steps["工程验收49-01"][0]
    floor = original["expect"]["stream_checks"]["tool_argument_streaming"]
    text = 'An etched "stripe"'
    compact = json.dumps({"label": text}, separators=(",", ":"))
    spaces = " " * (floor + offset - len(compact))
    label = text + spaces
    step = {**original, "expect": {**original["expect"], "arguments_schema": {"const": {"label": label}}}}
    arguments = json.dumps({"label": label}, separators=(",", ":"))
    assert len(arguments) == floor + offset
    prefix, suffix = arguments.split(spaces)
    escape_boundary = prefix.index('\\"') + 1
    parts = (" \t" + prefix[:escape_boundary], prefix[escape_boundary:], spaces, suffix + "\r\n")
    frames = [text_frames()[0], tool_frame(0, "draft_label", "sample"),
              *(args_frame(0, part) for part in parts), frame({}, "tool_calls")]
    assert check(step, frames) == want


def test_finalized_schema_failure_is_preserved_without_done(steps):
    original = steps["工程验收49-01"][0]
    step = {**original, "expect": {**original["expect"], "arguments_schema": {
        "type": "object", "properties": {"label": {"type": "string"}}, "required": ["label"],
    }}}
    arguments = json.dumps({"label": False, "notes": "tile " * 60})
    frames = [text_frames()[0], tool_frame(0, "draft_label", "sample"),
              args_frame(0, arguments[:50]), args_frame(0, arguments[50:]), frame({}, "tool_calls")]
    assert check(step, frames, done=False) == ("failed", {"response_incomplete", "arguments_schema_mismatch"})


@pytest.mark.parametrize(("finish", "code"), [("length", "output_truncated"), ("content_filter", "generation_filtered")])
def test_abnormal_finish_does_not_finalize_tool_arguments(steps, finish, code):
    step = steps["工程验收49-01"][0]
    frames = [text_frames()[0], tool_frame(0, "draft_label", "sample"),
              args_frame(0, '{"label":"' + "partial " * 50), frame({}, finish)]
    for done in (True, False):
        codes = {code} if done else {code, "response_incomplete"}
        assert check(step, frames, done=done) == ("inconclusive", codes)


def test_malformed_finish_is_not_evidence_of_finalized_arguments(steps):
    step = steps["工程验收49-01"][0]
    frames = [text_frames()[0], tool_frame(0, "draft_label", "sample"),
              args_frame(0, '{"label":"' + "partial " * 50), frame({"content": ""}, "tool_calls")]
    assert check(step, frames, done=False) == ("failed", {"response_incomplete", "response_invalid"})


def selected_score_frames(step_index):
    start, text, finish = text_frames()
    if step_index == 0:
        increments = [text, frame({"content": " sample"})]
    elif step_index == 1:
        increments = [frame({"reasoning_content": "compare"}), text]
    else:
        increments, finish = tool_frames(), frame({}, "tool_calls")
    # The official opening sequence is mode dependent: think mode starts
    # [extra_id_1]think[extra_id_3] (163587, 39964, 163589), non-think starts
    # [extra_id_1]response[extra_id_3] (163587, 12092, 163589). The three pending
    # positions carry exactly that sequence.
    thinking = step_index == 1
    second = 39964 if thinking else 12092
    increments[0]["choices"][0]["internal_content"] = (
        [{"token_ids": [163587, second], "logprobs": [-9999, -9999.0]}] if thinking else
        [{"token_ids": [163587], "logprobs": [-9999]}, {"token_ids": [second], "logprobs": [-9999.0]}]
    )
    increments[1]["choices"][0]["internal_content"] = [
        {"token_ids": [163589, 80, 82, 85], "logprobs": [-9999.0, 0.0, -9999.0, -12345.25]},
    ]
    for chunk in increments[2:]:
        chunk["choices"][0]["internal_content"] = [{"token_ids": [96], "logprobs": [-0.25]}]
    return [start, *increments, finish]


@pytest.mark.parametrize("step_index", [0, 1, 2], ids=["text", "reasoning", "tool"])
def test_internal_content_is_required_on_each_substantive_delta(steps, step_index):
    step = steps["共享-render-02"][step_index]
    frames = selected_score_frames(step_index)
    assert check(step, frames) == ("passed", set())
    for chunk in frames[1:-1]:
        choice = chunk["choices"][0]
        entries = choice.pop("internal_content")
        assert check(step, frames) == ("failed", {"stream_internal_content_invalid"})
        choice["internal_content"] = entries


@pytest.mark.parametrize(("step_index", "chunk", "entry", "offset", "score", "code"), [
    (0, 1, 0, 0, 0.0, "stream_internal_pending_logprob_invalid"),
    (0, 1, 1, 0, -0.625, "stream_internal_pending_logprob_invalid"),
    (1, 1, 0, 1, -9998.99995, "stream_internal_pending_logprob_invalid"),
    (2, 2, 0, 0, 0.0, "stream_internal_pending_logprob_invalid"),
    (1, 2, 0, 1, 0.25, "stream_internal_logprobs_invalid"),
], ids=["first-zero", "second-entry-negative", "second-slot-near-sentinel", "later-frame-zero", "positive-sampled-score"])
def test_internal_selected_scores_validate_order_and_exact_paths(steps, step_index, chunk, entry, offset, score, code):
    frames = selected_score_frames(step_index)
    entries = frames[chunk]["choices"][0]["internal_content"]
    entries[entry]["logprobs"][offset] = score
    status, problems = verdict(steps["共享-render-02"][step_index], frames)
    assert status == "failed"
    problem, = problems
    assert problem["code"] == code
    assert problem["path"] == ["response", "chunks", chunk, "choices", 0, "internal_content", entry, "logprobs", offset]
    assert problem["actual"] == score
    if code == "stream_internal_pending_logprob_invalid":
        assert problem["expected"] == -9999.0


@pytest.mark.parametrize("score", [float("nan"), float("inf"), float("-inf")], ids=["nan", "positive-infinity", "negative-infinity"])
def test_internal_selected_nonfinite_score_is_not_accepted_on_the_wire(steps, score):
    frames = selected_score_frames(0)
    frames[2]["choices"][0]["internal_content"][0]["logprobs"][1] = score
    assert check(steps["共享-render-02"][0], frames) == ("failed", {"response_invalid"})


@pytest.mark.parametrize("finish", [False, True], ids=["no-finish", "finish-no-done"])
def test_internal_pending_prefix_checks_only_observed_slots_at_eof(steps, finish):
    start, emitted, _, terminal = selected_score_frames(0)
    frames = [start, emitted, terminal] if finish else [start, emitted]
    step = steps["共享-render-02"][0]
    assert check(step, frames, done=False) == ("inconclusive", {"response_incomplete"})
    emitted["choices"][0]["internal_content"][1]["logprobs"][0] = -1.5
    assert check(step, frames, done=False) == ("failed", {"response_incomplete", "stream_internal_pending_logprob_invalid"})


def test_internal_pending_prefix_short_complete_stream_is_not_a_pass(steps):
    start, emitted, _, terminal = selected_score_frames(0)
    status, problems = verdict(steps["共享-render-02"][0], [start, emitted, terminal])
    assert status == "failed"
    problem, = problems
    assert (problem["code"], problem["expected"], problem["actual"]) == ("stream_internal_pending_prefix_short", 3, 2)


def test_internal_pending_prefix_does_not_shift_when_an_entry_is_malformed(steps):
    frames = selected_score_frames(0)
    entries = frames[1]["choices"][0]["internal_content"]
    del entries[0]["logprobs"]
    # Later valid scores cannot be relabeled as pending after a malformed entry.
    assert check(steps["共享-render-02"][0], frames) == ("failed", {"stream_internal_logprobs_invalid"})


@pytest.mark.parametrize(("entry", "code"), [
    ({"token_id": [11], "logprobs": [-1]}, "stream_internal_token_ids_invalid"),
    ({"token_ids": [11], "token_id": [11], "logprobs": [-1]}, "stream_internal_token_ids_invalid"),
    ({"token_ids": []}, "stream_internal_token_ids_invalid"),
    ({"token_ids": [True]}, "stream_internal_token_ids_invalid"),
    ({"token_ids": [-1]}, "stream_internal_token_ids_invalid"),
    ({"token_ids": [1.25]}, "stream_internal_token_ids_invalid"),
    ({"token_ids": [11]}, "stream_internal_logprobs_invalid"),
    ({"token_ids": [11, 12], "logprobs": [-1]}, "stream_internal_logprobs_invalid"),
    ({"token_ids": [11], "logprobs": [None]}, "stream_internal_logprobs_invalid"),
    ({"token_ids": [11], "logprobs": [False]}, "stream_internal_logprobs_invalid"),
])
def test_internal_content_requires_aligned_selected_logprobs(steps, entry, code):
    frames = text_frames()
    frames[1]["choices"][0]["internal_content"] = [entry]
    assert check(steps["共享-render-02"][0], frames) == ("failed", {code})


def test_internal_content_rejects_delta_placement_and_no_witness(steps):
    start, text, finish = text_frames()
    text["choices"][0]["delta"]["internal_content"] = [{"token_ids": [11], "logprobs": [-1]}]
    step = steps["共享-render-02"][0]
    assert check(step, [start, text, finish]) == ("failed", {"stream_internal_content_invalid", "stream_internal_content_position"})
    start["choices"][0]["internal_content"] = [{"token_ids": [11], "logprobs": [-9999.0]}]
    assert check(step, [start, finish]) == ("inconclusive", {"stream_scenario_unobserved"})
    assert check(steps["共享-render-02"][2], [start, finish]) == ("failed", {"tool_call_missing", "stream_scenario_unobserved"})


@pytest.mark.parametrize(("scores", "done"), [
    ([-9999.0, -9999.0, -0.875], True),
    ([-9999.0, -9999.0, -0.875], False),
    ([-9999.0, -9999.0, 0.0], True),
    ([-9999.0, -9999.0, 0.0], False),
    ([-9999.0, -9999.0], True),
], ids=["negative-done", "negative-eof", "zero-done", "zero-eof", "short-done"])
def test_internal_pending_prefix_does_not_cross_misplaced_opening_metadata(steps, scores, done):
    start, text, finish = text_frames()
    start["choices"][0]["delta"]["internal_content"] = [{"token_ids": [319], "logprobs": [-9999.0]}]
    text["choices"][0]["internal_content"] = [{"token_ids": [721, 864, 934][:len(scores)], "logprobs": scores}]
    frames = [start, text, finish] if done else [start, text]
    status, problems = verdict(steps["共享-render-02"][0], frames, done=done)
    assert status == "failed"
    assert [(p["code"], p["path"]) for p in problems if p["code"] != "response_incomplete"] == [
        ("stream_internal_content_position", ["response", "chunks", 0, "choices", 0, "delta", "internal_content"]),
    ]
    assert {p["actual"]["code"] for p in problems if p["code"] == "response_incomplete"} == (
        set() if done else {"stream_finish_count_invalid", "stream_done_missing"}
    )


def test_internal_placement_gap_keeps_independent_score_range_errors(steps):
    start, text, finish = text_frames()
    opening = start["choices"][0]
    opening["delta"]["internal_content"] = [{"token_ids": [519], "logprobs": [-9999.0]}]
    opening["internal_content"] = [{"token_ids": [628, 632], "logprobs": [-9999.0, -0.375]}]
    text["choices"][0]["internal_content"] = [{"token_ids": [701, 827], "logprobs": [-0.75, 0.625]}]
    status, problems = verdict(steps["共享-render-02"][0], [start, text, finish])
    assert status == "failed"
    assert [(p["code"], p["path"]) for p in problems] == [
        ("stream_internal_content_position", ["response", "chunks", 0, "choices", 0, "delta", "internal_content"]),
        ("stream_internal_logprobs_invalid", ["response", "chunks", 1, "choices", 0, "internal_content", 0, "logprobs", 1]),
    ]
    assert problems[-1]["actual"] == 0.625


def test_internal_placement_gap_keeps_pending_score_failure_before_it(steps):
    frames = selected_score_frames(0)
    frames[1]["choices"][0]["internal_content"][0]["logprobs"][0] = -0.375
    frames[2]["choices"][0]["delta"]["internal_content"] = [{"token_ids": [419], "logprobs": [-9999.0]}]
    status, problems = verdict(steps["共享-render-02"][0], frames)
    assert status == "failed"
    assert [(p["code"], p["path"]) for p in problems] == [
        ("stream_internal_pending_logprob_invalid", ["response", "chunks", 1, "choices", 0, "internal_content", 0, "logprobs", 0]),
        ("stream_internal_content_position", ["response", "chunks", 2, "choices", 0, "delta", "internal_content"]),
    ]


def logprob_frames():
    start, _, finish = text_frames()
    text = frame({"content": "é"})
    entry = {"token": "é", "logprob": -0.5, "bytes": [195, 169], "top_logprobs": [
        {"token": chr(97 + index), "logprob": None, "bytes": None} for index in range(20)
    ]}
    text["choices"][0]["logprobs"] = {"content": [entry]}
    finish["choices"][0]["logprobs"] = {"content": []}
    return [start, text, finish], entry


@pytest.mark.parametrize(("fault", "code"), [
    ("ok", None), ("opening", "stream_logprobs_unexpected"), ("finish", "stream_logprobs_invalid"),
    ("content", "stream_logprobs_invalid"), ("empty", "stream_logprobs_invalid"),
    ("five", "stream_top_logprobs_invalid"), ("top_missing", "stream_top_logprobs_invalid"),
    ("missing_bytes", "stream_logprob_entry_invalid"), ("missing_logprob", "stream_logprob_entry_invalid"),
    ("wrong_bytes", "stream_logprob_entry_invalid"), ("out_of_range", "stream_logprob_entry_invalid"),
    ("candidate_missing_bytes", "stream_logprob_entry_invalid"), ("candidate_bool", "stream_logprob_entry_invalid"),
    ("candidate_wrong_bytes", "stream_logprob_entry_invalid"),
])
def test_public_logprobs_require_twenty_and_per_frame_structure(steps, fault, code):
    frames, entry = logprob_frames()
    if fault == "opening":
        frames[0]["choices"][0]["logprobs"] = None
    elif fault == "finish":
        del frames[-1]["choices"][0]["logprobs"]
    elif fault == "content":
        # Valid logprobs elsewhere must not mask a missing frame.
        frames.insert(1, frame({"content": "missing"}))
    elif fault == "empty":
        frames[1]["choices"][0]["logprobs"]["content"] = []
    elif fault == "five":
        del entry["top_logprobs"][5:]
    elif fault == "top_missing":
        del entry["top_logprobs"]
    elif fault == "missing_bytes":
        del entry["bytes"]
    elif fault == "missing_logprob":
        del entry["logprob"]
    elif fault == "wrong_bytes":
        entry["bytes"] = [120]
    elif fault == "out_of_range":
        entry["bytes"] = [256]
    elif fault == "candidate_missing_bytes":
        del entry["top_logprobs"][19]["bytes"]
    elif fault == "candidate_bool":
        entry["top_logprobs"][19]["logprob"] = True
    elif fault == "candidate_wrong_bytes":
        entry["top_logprobs"][19]["bytes"] = [98]
    assert check(steps["工程验收48-01"][0], frames) == (("failed", {code}) if code else ("passed", set()))


def test_public_logprobs_negative_control_and_missing_text(steps):
    requested, plain = steps["工程验收48-01"]
    frames, _ = logprob_frames()
    frames[1]["choices"][0]["internal_content"] = [{"token_ids": [11], "logprobs": [0.0]}]
    assert check(requested, frames) == ("passed", set())  # Public scores use a different oracle.
    assert check(requested, [frames[0], frames[-1]]) == ("inconclusive", {"stream_scenario_unobserved"})
    assert check(plain, text_frames()) == ("passed", set())
    assert check(plain, frames) == ("failed", {"stream_logprobs_unexpected"})
    frames = text_frames()
    frames[1]["choices"][0]["delta"]["logprobs"] = None
    frames[2]["logprobs"] = None
    assert check(plain, frames) == ("failed", {"stream_logprobs_position"})


def usage():
    return {"prompt_tokens": 4, "completion_tokens": 2, "total_tokens": 6,
            "prompt_tokens_details": {"cached_tokens": 0}, "completion_tokens_details": {"reasoning_tokens": 0}}


def test_usage_positions_are_checked_separately_before_aggregation(steps):
    enabled, disabled = steps["共享-usage-02"]
    frames = text_frames()
    summary = {"choices": [], "usage": usage()}
    frames[-1]["choices"][0]["usage"] = usage()
    assert check(enabled, [*frames, summary]) == ("passed", set())
    assert check(enabled, frames) == ("failed", {"stream_usage_summary_missing"})
    frames[-1]["choices"][0]["finish_reason"] = "length"
    assert check(enabled, frames) == ("failed", {"output_truncated", "stream_usage_summary_missing"})
    frames[-1]["choices"][0]["finish_reason"] = "stop"
    assert check(enabled, frames, done=False) == ("inconclusive", {"response_incomplete"})
    assert check(disabled, frames) == ("passed", set())
    # An unrequested otherwise well-shaped summary is advisory, not a P0 failure.
    assert check(disabled, [*frames, summary]) == ("passed", set())
    for step in steps["共享-usage-03"]:
        assert check(step, frames) == ("passed", set())
        assert check(step, [*frames, summary]) == ("failed", {"stream_usage_summary_unrequested"})
    frames[-1]["usage"] = usage()
    assert check(enabled, [*frames, summary]) == ("failed", {"stream_usage_position"})
    del frames[-1]["usage"]
    del frames[-1]["choices"][0]["usage"]
    assert check(enabled, [*frames, summary]) == ("failed", {"stream_finish_usage_missing"})


@pytest.mark.parametrize("location", ["intermediate", "finish", "summary"])
def test_usage_counter_types_are_checked_in_every_observed_position(steps, location):
    frames = text_frames()
    frames[-1]["choices"][0]["usage"] = usage()
    frames.append({"choices": [], "usage": usage()})
    position = {"intermediate": frames[1]["choices"][0], "finish": frames[-2]["choices"][0], "summary": frames[-1]}[location]
    position["usage"] = usage()
    position["usage"]["prompt_tokens_details"]["cached_tokens"] = False
    codes = {"stream_usage_invalid"}
    if location == "intermediate":
        codes.add("stream_usage_position")
    assert check(steps["共享-usage-02"][0], frames) == ("failed", codes)


@pytest.mark.parametrize(("indices", "ids", "status", "codes"), [
    ([0, 1], ["lookup_bay_9", "lookup_bay_10"], "passed", set()),
    ([0, 1], ["arbitrary-key", "lookup_bay_10"], "passed", set()),
    ([0, 1], ["lookup_bay_9", "lookup_bay_11"], "failed", {"stream_tool_id_suffix"}),
    ([0, 1], ["lookup_bay_2", "another-key"], "failed", {"stream_tool_id_suffix"}),
    ([0, 1], ["lookup_time_8", "another-key"], "failed", {"stream_tool_id_reused"}),
    ([0, 2], ["arbitrary-key", "another-key"], "failed", {"stream_tool_index_order"}),
])
def test_history_uses_largest_cross_name_suffix_and_response_local_call_indices(steps, indices, ids, status, codes):
    calls = [chunk for index, call_id in zip(indices, ids, strict=True) for chunk in tool_frames(index, "lookup_bay", call_id)]
    frames = [text_frames()[0], *calls, frame({}, "tool_calls")]
    assert check(steps["共享-tool-01"][0], frames) == (status, codes)


def test_history_needs_distinct_tool_starts_for_clustering(steps):
    first = tool_frames(0, "lookup_bay", "lookup_bay_9")
    second = tool_frames(1, "lookup_bay", "lookup_bay_10")
    calls = [call for chunk in [*first, *second] for call in chunk["choices"][0]["delta"]["tool_calls"]]
    frames = [text_frames()[0], frame({"tool_calls": calls}), frame({}, "tool_calls")]
    assert check(steps["共享-tool-01"][0], frames) == ("inconclusive", {"stream_scenario_unobserved"})


def test_envelope_rejects_a_non_objectid_id_without_a_runner_error(steps):
    frames = text_frames()
    # A real deployment returned chatcmpl-<uuid>; the check must report the
    # contract violation rather than raising on its own call signature.
    raw = "".join("data: " + json.dumps({"id": "chatcmpl-4d6ccd76-e054-470b-8fc0-22bd39892e60",
                                          "model": "local", "object": "chat.completion.chunk",
                                          "created": 0, **chunk}) + "\n\n" for chunk in frames)
    reply = parse_reply(200, raw + "data: [DONE]\n\n", stream=True)
    step = steps["共享-assemble-02"][0]
    request = {**read_request(step, workspace_root()), "stream": True}
    problems = assert_reply(reply, {**step["expect"]}, [], request=request)
    assert {problem["code"] for problem in problems} == {"stream_id_format_invalid"}
    assert problems[0]["path"] == ["response", "chunks", 0, "id"]
    assert problems[0]["expected"] == "chatcmpl-<24 hex>"
    assert problems[0]["actual"] == "chatcmpl-4d6ccd76-e054-470b-8fc0-22bd39892e60"


def test_stop_leak_reports_the_offending_value_without_a_runner_error(steps):
    step = steps["工程验收32-01"][0]
    frames = [frame({"role": "assistant", "content": None}),
              frame({"content": "one, two, SENTINEL"}),
              frame({}, "stop")]
    status, codes = check(step, frames)
    assert status == "failed"
    assert codes == {"stream_stop_leaked"}
