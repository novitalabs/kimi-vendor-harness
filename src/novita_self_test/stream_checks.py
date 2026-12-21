"""Selected streaming oracles over the retained SSE frames, not merged output."""

from __future__ import annotations

import math
import re
from collections import Counter

from .contracts import issue

CHANNELS = ("content", "reasoning_content", "tool_calls")
# Pending positions in the selected Kimi internal-content regression only.
PENDING_SCORE_SLOTS = 3
MISSING_SELECTED_LOGPROB = -9999.0
# Generated prefix of the tokenized context, per the official K3.1 streaming
# contract: think mode opens `[extra_id_1]think[extra_id_3]`, non-think opens
# `[extra_id_1]response[extra_id_3]`, and a tool call after thinking must first
# close the think channel.
THINK_PREFIX = [163587, 39964, 163589]
RESPONSE_PREFIX = [163587, 12092, 163589]
THINK_CLOSE = [163588, 39964, 163589]
TOOL_OPEN = [163587, 10257, 4453]
OBJECT_ID_RE = re.compile(r"chatcmpl-[0-9a-f]{24}")


def _thinking_enabled(request: dict) -> bool:
    """K3.1 defaults to thinking; only an explicit disable turns it off."""
    thinking = request.get("thinking")
    if isinstance(thinking, dict):
        return thinking.get("type") != "disabled"
    return request.get("reasoning_effort") != "none"


def _find_sequence(values: list[int], target: list[int]) -> int:
    for start in range(len(values) - len(target) + 1):
        if values[start:start + len(target)] == target:
            return start
    return -1


def _choices(chunks):
    # The base parser diagnoses malformed envelopes and supports only choice 0.
    for frame, chunk in enumerate(chunks):
        choices = chunk.get("choices")
        if isinstance(choices, list):
            for index, choice in enumerate(choices):
                if (isinstance(choice, dict) and type(choice.get("index")) is int
                        and choice["index"] == 0 and isinstance(choice.get("delta"), dict)):
                    yield choice, ["response", "chunks", frame, "choices", index]


def _finite_score(value: object) -> bool:
    return type(value) is int or (type(value) is float and math.isfinite(value))


def _internal_content(choices, request, channels, complete, add):
    observed = set()
    pending_slots = 0
    prefix_aligned = True
    flat_tokens: list[int] = []
    saw_tool_delta = False
    for choice, path in choices:
        delta = choice["delta"]
        increments = {key for key in CHANNELS if delta.get(key)}
        observed.update(increments)
        saw_tool_delta |= "tool_calls" in increments
        if "internal_content" in delta:
            add("stream_internal_content_position", "internal_content belongs on the choice, not the delta",
                path=[*path, "delta", "internal_content"])
            # Ignoring misplaced metadata leaves a gap in the ordered prefix.
            prefix_aligned = False
        entries = choice.get("internal_content")
        if not increments and entries is None:
            continue
        path = [*path, "internal_content"]
        if not isinstance(entries, list) or (increments and not entries):
            add("stream_internal_content_invalid", "substantive deltas need a nonempty choice-level internal_content array", path=path)
            prefix_aligned = False
            continue
        for index, entry in enumerate(entries):
            token_ids = entry.get("token_ids") if isinstance(entry, dict) else None
            if (not isinstance(token_ids, list) or not token_ids or "token_id" in entry
                    or any(type(token) is not int or token < 0 for token in token_ids)):
                add("stream_internal_token_ids_invalid", "use token_ids, a nonempty array of nonnegative integers, not token_id",
                    path=[*path, index, "token_ids"])
                prefix_aligned = False
                continue
            flat_tokens.extend(token_ids)
            logprobs = entry.get("logprobs")
            if (not isinstance(logprobs, list) or len(logprobs) != len(token_ids)
                    or any(not _finite_score(value) for value in logprobs)):
                add("stream_internal_logprobs_invalid", "selected logprobs must be finite numbers and match token_ids in length",
                    path=[*path, index, "logprobs"])
                prefix_aligned = False
                continue
            # Only aligned entries contribute to the ordered prefix. After a
            # malformed entry, later scores cannot establish prefix positions.
            for offset, value in enumerate(logprobs):
                if prefix_aligned and pending_slots < PENDING_SCORE_SLOTS:
                    pending_slots += 1
                    if value != MISSING_SELECTED_LOGPROB:
                        add("stream_internal_pending_logprob_invalid", "pending token requires the missing selected logprob sentinel",
                            expected=MISSING_SELECTED_LOGPROB, actual=value, path=[*path, index, "logprobs", offset])
                elif value > 0:
                    add("stream_internal_logprobs_invalid", "selected logprob must be non-positive",
                        actual=value, path=[*path, index, "logprobs", offset])
    expected_prefix = THINK_PREFIX if _thinking_enabled(request) else RESPONSE_PREFIX
    # A prefix shorter than the contract's opening sequence cannot be compared
    # without inventing missing tokens; the pending-score check covers it.
    if prefix_aligned and len(flat_tokens) >= len(expected_prefix) and flat_tokens[:3] != expected_prefix:
        add("stream_internal_prefix_invalid", "pending prefix must match the selected thinking mode",
            expected=expected_prefix, actual=flat_tokens[:3], path=["response", "internal_content", "token_ids"])
    if prefix_aligned and _thinking_enabled(request) and saw_tool_delta:
        close_at, open_at = _find_sequence(flat_tokens, THINK_CLOSE), _find_sequence(flat_tokens, TOOL_OPEN)
        if open_at >= 0 and (close_at < 0 or close_at > open_at):
            add("stream_internal_think_close_missing", "a tool call after thinking must close the think channel first",
                expected=THINK_CLOSE, actual=flat_tokens[max(open_at - 3, 0):open_at + 3],
                path=["response", "internal_content", "token_ids"])
    if complete:
        if missing := set(channels) - observed:
            add("stream_scenario_unobserved", "requested delta channels did not occur", actual=sorted(missing))
        elif prefix_aligned and pending_slots < PENDING_SCORE_SLOTS:
            add("stream_internal_pending_prefix_short", "finished stream did not deliver the pending score prefix",
                expected=PENDING_SCORE_SLOTS, actual=pending_slots)


def _logprob_entry(entry, path, add):
    if not isinstance(entry, dict):
        add("stream_logprob_entry_invalid", "logprob entry must be an object", path=path)
        return
    token, value, octets = entry.get("token"), entry.get("logprob"), entry.get("bytes")
    encoded = None
    if isinstance(token, str):
        try:
            encoded = token.encode("utf-8")
        except UnicodeEncodeError:
            add("stream_logprob_entry_invalid", "token must be UTF-8 encodable", path=[*path, "token"])
    else:
        add("stream_logprob_entry_invalid", "token must be a string", path=[*path, "token"])
    if "logprob" not in entry or (value is not None and type(value) not in (int, float)):
        add("stream_logprob_entry_invalid", "logprob must be present as a number or null", path=[*path, "logprob"])
    valid_bytes = octets is None or isinstance(octets, list) and all(type(item) is int and 0 <= item <= 255 for item in octets)
    if valid_bytes and octets is not None and encoded is not None:
        valid_bytes = bytes(octets) == encoded
    if "bytes" not in entry or not valid_bytes:
        add("stream_logprob_entry_invalid", "bytes must be present as UTF-8 bytes matching token, or null", path=[*path, "bytes"])


def _logprobs(chunks, choices, request, complete, add):
    requested = request.get("logprobs") is True
    top_count = request.get("top_logprobs")
    saw_content = False
    for index, chunk in enumerate(chunks):
        if "logprobs" in chunk:
            add("stream_logprobs_position", "logprobs belongs on a choice, not the response chunk",
                path=["response", "chunks", index, "logprobs"])
    for index, (choice, path) in enumerate(choices):
        delta = choice["delta"]
        content = isinstance(delta.get("content"), str) and bool(delta["content"])
        saw_content |= content
        role_only = index == 0 and "role" in delta and not any(delta.get(key) for key in CHANNELS)
        if "logprobs" in delta:
            add("stream_logprobs_position", "logprobs belongs on the choice, not the delta", path=[*path, "delta", "logprobs"])
        path = [*path, "logprobs"]
        if not requested or role_only:
            if "logprobs" in choice:
                add("stream_logprobs_unexpected", "logprobs not allowed on this choice", path=path)
            continue
        if not content and choice.get("finish_reason") is None and "logprobs" not in choice:
            continue
        payload = choice.get("logprobs")
        entries = payload.get("content") if isinstance(payload, dict) else None
        if not isinstance(entries, list) or (content and not entries):
            add("stream_logprobs_invalid", "content and finish frames require logprobs.content; text needs token entries", path=path)
            continue
        for offset, entry in enumerate(entries):
            entry_path = [*path, "content", offset]
            _logprob_entry(entry, entry_path, add)
            if not isinstance(entry, dict) or (top_count is None and "top_logprobs" not in entry):
                continue
            top = entry.get("top_logprobs")
            top_path = [*entry_path, "top_logprobs"]
            if not isinstance(top, list) or (top_count is not None and len(top) != top_count):
                add("stream_top_logprobs_invalid", "top_logprobs must match the requested count", expected=top_count,
                    actual=len(top) if isinstance(top, list) else None, path=top_path)
            if isinstance(top, list):
                for candidate, token in enumerate(top):
                    _logprob_entry(token, [*top_path, candidate], add)
    if complete and not saw_content:
        add("stream_scenario_unobserved", "no text delta to exercise the logprobs scenario")


def _argument_fragment(text: str, state: tuple[bool, bool]) -> tuple[tuple[bool, bool], int]:
    # JSON whitespace outside strings is padding; inside strings it is data.
    # Track quotes and escapes across fragments without changing the wire text.
    in_string, escaped = state
    payload_chars = 0
    for char in text:
        if in_string or char not in " \t\r\n":
            payload_chars += 1
        if escaped:
            escaped = False
        elif char == '"':
            in_string = not in_string
        elif in_string and char == "\\":
            escaped = True
    return (in_string, escaped), payload_chars


def _tool_checks(choices, calls, request, checks, complete, tool_choice_finished, add):
    after_tools = checks.get("no_content_after_tools")
    arg_min = checks.get("tool_argument_streaming") if tool_choice_finished else None
    history = checks.get("tool_history")
    indices, argument_frames = set(), Counter()
    argument_chars: Counter[int] = Counter()
    argument_state: dict[int, tuple[bool, bool]] = {}
    last_index = None
    saw_tools = False
    tool_start_frames = 0
    for choice, path in choices:
        if choice.get("finish_reason") is not None:
            break
        delta = choice["delta"]
        tools = delta.get("tool_calls")
        has_tools = isinstance(tools, list) and bool(tools)
        if after_tools and saw_tools and "content" in delta and not has_tools:
            add("stream_content_after_tools", "independent content delta after a tool delta and before finish",
                path=[*path, "delta", "content"])
        if not isinstance(tools, list) or not tools:
            continue
        saw_tools = True
        started_call = False
        with_arguments = set()
        for offset, tool in enumerate(tools):
            if not isinstance(tool, dict) or type(tool.get("index")) is not int or tool["index"] < 0:
                continue
            index = tool["index"]
            new_slot = index not in indices
            started_call |= new_slot
            if history and ((new_slot and index != len(indices)) or (not new_slot and index != last_index)):
                add("stream_tool_index_order", "tool indices must start at zero, advance by one, and not reopen",
                    path=[*path, "delta", "tool_calls", offset, "index"])
            function = tool.get("function")
            args = function.get("arguments") if isinstance(function, dict) else None
            if arg_min is not None and isinstance(args, str) and args:
                argument_state[index], payload_chars = _argument_fragment(args, argument_state.get(index, (False, False)))
                if payload_chars:
                    argument_chars[index] += payload_chars
                    with_arguments.add(index)
            indices.add(index)
            last_index = index
        argument_frames.update(with_arguments)  # Multiple fragments in one SSE frame count once.
        tool_start_frames += started_call
    if complete and after_tools and calls and tool_start_frames < 2:
        add("stream_scenario_unobserved", "tool calls must start in separate frames to exercise the gap between calls")
    if arg_min is not None:
        for index, call in enumerate(calls):
            path = ["response", "calls", index, "arguments"]
            payload_chars = argument_chars[call["index"]]
            if payload_chars < arg_min:
                if complete:
                    add("stream_scenario_unobserved", "argument payload was too short to test buffering", expected=arg_min,
                        actual=payload_chars, path=path)
            elif argument_frames[call["index"]] < 2:
                add("stream_tool_arguments_buffered", "long arguments need payload in at least two SSE frames",
                    expected=2, actual=argument_frames[call["index"]], path=path)
    if history:
        if complete and calls and tool_start_frames < 2:
            add("stream_scenario_unobserved", "tool calls must start in separate frames to check history clustering")
        _tool_history(calls, request, add)


def _named_suffix(call_id, name):
    prefix, _, suffix = call_id.rpartition("_")
    if prefix == name and suffix.isascii() and suffix.isdecimal():
        return suffix.lstrip("0") or "0"
    return None  # Opaque ids are allowed, but must not collide with history.


def _tool_history(calls, request, add):
    history_ids = set()
    suffixes = []
    for message in request["messages"]:
        tools = message.get("tool_calls")
        if not isinstance(tools, list):
            continue
        for tool in tools:
            if not isinstance(tool, dict) or not isinstance(tool.get("id"), str):
                continue
            history_ids.add(tool["id"])
            function = tool.get("function")
            suffix = _named_suffix(tool["id"], function.get("name")) if isinstance(function, dict) else None
            if suffix is not None:
                suffixes.append(int(suffix))
    if not history_ids:
        add("stream_scenario_unobserved", "no historical tool id to test continuity")
        return
    start = max(suffixes, default=-1) + 1
    for index, call in enumerate(calls):
        path = ["response", "calls", index, "id"]
        if call["id"] in history_ids:
            add("stream_tool_id_reused", "new tool id collides with history", path=path)
        suffix = _named_suffix(call["id"], call["name"])
        if suffix is not None and suffix != str(start + call["index"]):
            add("stream_tool_id_suffix", "named tool id must continue the largest historical suffix",
                expected=start + call["index"], path=path)


def _usage_details(usage, path, add):
    if not isinstance(usage, dict):
        add("stream_usage_invalid", "usage must be an object", path=path)
        return
    for keys in (("prompt_tokens",), ("completion_tokens",), ("total_tokens",),
                 ("completion_tokens_details", "reasoning_tokens"), ("prompt_tokens_details", "cached_tokens")):
        parent = usage if len(keys) == 1 else usage.get(keys[0])
        value = parent.get(keys[-1]) if isinstance(parent, dict) else None
        if type(value) is not int or value < 0:
            add("stream_usage_invalid", "usage counter must be a nonnegative integer", path=[*path, *keys])


def _usage(chunks, choices, request, checks, done, add):
    require_usage = checks.get("usage")
    saw_summary = False
    for index, chunk in enumerate(chunks):
        summary = chunk.get("choices") == []
        saw_summary |= summary
        path = ["response", "chunks", index, "usage"]
        if summary and checks.get("no_usage_summary"):
            add("stream_usage_summary_unrequested", "usage summary was not requested", path=path)
        if require_usage and chunk.get("usage") is not None:
            if not summary:
                add("stream_usage_position", "top-level usage belongs only in the summary frame", path=path)
            _usage_details(chunk["usage"], path, add)
    if not require_usage:
        return
    if done and request.get("stream_options", {}).get("include_usage") is True and not saw_summary:
        add("stream_usage_summary_missing", "requested usage summary did not arrive")
    for choice, path in choices:
        usage = choice.get("usage")
        if choice.get("finish_reason") is not None and usage is None:
            add("stream_finish_usage_missing", "finish frame needs choice-level usage", path=[*path, "usage"])
        elif usage is not None:
            if choice.get("finish_reason") is None:
                add("stream_usage_position", "intermediate choices must omit usage or set it to null",
                    path=[*path, "usage"])
            _usage_details(usage, [*path, "usage"], add)


def _thinking_frames(choices, checks, complete, add):
    """P0.12 permits an empty string. P1.7 also checks boundary position."""
    boundary = checks.get("thinking_boundary")
    saw_string = saw_text = closed = early_output = False
    for choice, path in choices:
        if choice.get("finish_reason") is not None:
            continue
        delta = choice["delta"]
        reasoning = delta.get("reasoning_content")
        if "reasoning_content" in delta and ("content" in delta or "tool_calls" in delta):
            add("stream_channel_keys_overlap", "reasoning must have its own frame", path=[*path, "delta"])
        if isinstance(reasoning, str):
            saw_string = True
        if not boundary:
            continue
        if closed and "reasoning_content" in delta:
            add("stream_reasoning_after_boundary", "reasoning key after the boundary frame",
                path=[*path, "delta", "reasoning_content"])
        elif reasoning == "":
            if not saw_text:
                add("stream_thinking_boundary_missing", "boundary arrived before any nonempty reasoning",
                    path=[*path, "delta"])
            closed = True
        elif isinstance(reasoning, str):
            saw_text = True
        if not closed and not early_output and (delta.get("content") or delta.get("tool_calls")):
            add("stream_thinking_boundary_missing", "content or tool calls started before the empty reasoning_content boundary frame",
                path=[*path, "delta"])
            early_output = True
    if complete and checks.get("reasoning_delta") and not saw_string:
        add("reasoning_presence_mismatch", "expected at least one string reasoning_content delta")
    if complete and boundary and not closed and not early_output:
        add("stream_thinking_boundary_missing", "thinking output ended without an empty reasoning_content boundary frame")


def _envelope_checks(chunks, checks, add):
    if checks.get("no_error_frame"):
        for index, chunk in enumerate(chunks):
            if "error" in chunk:
                add("stream_error_frame", "streaming errors must use finish_reason, not an error frame",
                    path=["response", "chunks", index, "error"])
    if checks.get("id_format"):
        for index, chunk in enumerate(chunks):
            value = chunk.get("id")
            if not isinstance(value, str) or not OBJECT_ID_RE.fullmatch(value):
                add("stream_id_format_invalid", "id should be chatcmpl- plus a 24-character lowercase hex ObjectId",
                    expected="chatcmpl-<24 hex>", actual=value, path=["response", "chunks", index, "id"])


def _stop_sequence(choices, request, add):
    stop = request.get("stop")
    stops = [stop] if isinstance(stop, str) else list(stop or [])
    stops = [value for value in stops if isinstance(value, str) and value]
    if not stops:
        add("stream_scenario_unobserved", "no stop sequence was requested")
        return
    for choice, path in choices:
        if choice.get("finish_reason") is not None:
            continue
        content = choice["delta"].get("content")
        if not isinstance(content, str):
            continue
        for value in stops:
            if value in content:
                add("stream_stop_leaked", "a stop sequence must not appear in the delivered content",
                    expected=None, actual=value, path=[*path, "delta", "content"])


def check_stream(chunks, calls, request, checks, *, complete, done, tool_choice_finished):
    problems = []

    def add(code, message, **details):
        problems.append(issue(code, message, **details))

    choices = list(_choices(chunks))
    if checks.get("first_frame") and choices:
        choice, path = choices[0]
        delta = choice["delta"]
        if "tool_calls" in delta:
            add("stream_first_tool_calls", "first delta must not contain a tool_calls key", path=[*path, "delta", "tool_calls"])
        if "content" not in delta or delta["content"] not in (None, ""):
            add("stream_first_content", "first delta needs a content key with empty string or null", path=[*path, "delta", "content"])
    if checks.get("channel_exclusivity"):
        for choice, path in choices:
            if choice.get("finish_reason") is not None:
                continue
            present = [key for key in CHANNELS if key in choice["delta"]]
            if len(present) > 1:
                add("stream_channel_keys_overlap", "non-terminal delta has multiple channel keys",
                    actual=present, path=[*path, "delta"])
    if channels := checks.get("internal_content"):
        _internal_content(choices, request, channels, complete and done, add)
    if checks.get("reasoning_delta") or checks.get("thinking_boundary"):
        _thinking_frames(choices, checks, complete and done, add)
    if checks.get("stop_sequence"):
        _stop_sequence(choices, request, add)
    if checks.get("no_error_frame") or checks.get("id_format"):
        _envelope_checks(chunks, checks, add)
    if checks.get("logprobs"):
        _logprobs(chunks, choices, request, complete, add)
    if any(key in checks for key in ("no_content_after_tools", "tool_argument_streaming", "tool_history")):
        _tool_checks(choices, calls, request, checks, complete, tool_choice_finished, add)
    if checks.get("usage") or checks.get("no_usage_summary"):
        _usage(chunks, choices, request, checks, done, add)
    return problems
