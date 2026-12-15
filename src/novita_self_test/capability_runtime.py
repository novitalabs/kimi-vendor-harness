"""Bounded, replayable HTTP observations; no benchmark runtime or hidden retries."""
from __future__ import annotations

import asyncio
import gzip
import hashlib
import json
import math
import os
import re
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

from .case_catalog import iter_case_steps
from .config import (
    ConfigError,
    ServiceAccess,
    canonical_hash,
    redact,
    results_root,
    strict_json,
    workspace_root,
)
from .contracts import SCHEMA_VERSION, issue, oracle_validator, validate_contract
from .execution_plan import check_output_budget, verify_plan
from .model_contract import load_profile
from .item_rollup import item_summary
from .report_comparison import scenario_bindings, scenario_identity
from .reporting import evidence_lines, summarize, summary_lines
from .request_preparation import MAX_RESPONSE_BYTES, prepare_steps, token_parameter
from .scenario_binding import bind_request
from .stream_checks import check_stream
from .protocols import KIMI, ChatProtocol, resolve_protocol
from .target_contract import gate_summary
from .wire_issue import WireIssue

FINISH_REASONS = {"stop", "length", "tool_calls", "content_filter"}
SAFE_HEADERS = {
    "content-type", "date", "server", "traceparent", "x-request-id", "x-trace-id",
}


def safe_response_headers(headers: dict[str, str], protocol: ChatProtocol = KIMI) -> dict[str, str]:
    allowed = SAFE_HEADERS | protocol.response_headers
    return {key.lower(): value for key, value in headers.items() if key.lower() in allowed}


def _suspect_text(value: str) -> bool:
    """True when a delivered string is not clean UTF-8 text.

    A replacement char means the server split a multi-byte sequence across
    frames; a lone surrogate means it emitted an unpaired escape.
    """
    if "�" in value:
        return True
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return True
    return False


def service_failure(status: int | None, raw: str = "", errors: list[WireIssue] | None = None) -> str | None:
    if status in {401, 403, 407}:
        return "service_invalid"
    # Never interpret model-generated text as authentication/quota metadata.
    if status is not None and status != 200:
        try:
            error = json.loads(raw).get("error", {})
        except (ValueError, AttributeError):
            error = {}
        if isinstance(error, dict):
            text = " ".join(str(error.get(key, "")) for key in ("code", "type", "message")).lower()
            if re.search(r"insufficient[_ ](?:quota|credits|balance)|quota[_ ]exhausted|not enough (?:budget|balance)|billing quota", text):
                return "quota_exhausted"
        if status == 429:
            return "rate_limited"
        if status >= 500:
            return "service_unavailable"
    if status is None or any(error.category == "transport" for error in errors or []):
        return "execution_invalid"
    return None


@dataclass
class Reply:
    status: int | None
    raw: str = ""
    content: str = ""
    reasoning: str = ""
    calls: list[dict[str, Any]] = field(default_factory=list)
    finish_reason: str | None = None
    usage: dict[str, Any] | None = None
    headers: dict[str, str] = field(default_factory=dict)
    chunks: list[dict[str, Any]] = field(default_factory=list)
    done: bool = False
    incomplete: bool = False
    errors: list[WireIssue] = field(default_factory=list)
    raw_bytes_sha256: str | None = None
    invalid_utf8: list[dict[str, Any]] = field(default_factory=list)
    misplaced_reasoning: str | None = None
    matched_alternative: int | None = None
    http_version: str | None = None
    # Per-candidate channel state. Single-candidate replies still populate this
    # so a multi-candidate expectation can read it without a second parse.
    alternatives: dict[int, dict[str, Any]] = field(default_factory=dict)
    timing: dict[str, Any] = field(default_factory=dict)


def _text(value: Any, label: str, errors: list[WireIssue]) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        errors.append(WireIssue("field_type_invalid", f"response shape: {label} must be a string"))
        return ""
    return value


def _list(value: Any, label: str, *, optional: bool = False) -> list:
    if value is None and optional:
        return []
    if not isinstance(value, list):
        raise ValueError(f"{label} must be an array")
    return value


def _object(value: Any, label: str) -> dict:
    if not isinstance(value, dict):
        raise ValueError(f"{label} must be an object")
    return value


def _usage_objects(body: dict[str, Any]):
    if body.get("usage") is not None:
        yield body["usage"]
    choices = body.get("choices")
    if not isinstance(choices, list):
        return  # A malformed frame already has a protocol error.
    for choice in choices:
        if isinstance(choice, dict) and choice.get("usage") is not None:
            yield choice["usage"]


def usage_of(body: dict[str, Any]) -> Any:
    return next(_usage_objects(body), None)


def _reported_usages(reply: Reply):
    if reply.usage is not None:
        yield reply.usage
    for chunk in reply.chunks:
        yield from _usage_objects(chunk)
    for slot in reply.alternatives.values():
        if "usage" in slot:
            yield slot["usage"]


def _capture_usage(reply: Reply, body: dict) -> None:
    usage = usage_of(body)
    if usage is not None:
        reply.usage = _object(usage, "usage")


def _sse_payloads(text: str) -> list[str]:
    events, parts = [], []
    for line in re.split(r"\r\n|\r|\n", text):
        if line == "":
            if parts:
                events.append("\n".join(parts))
                parts = []
        elif line.startswith("data:"):
            parts.append(line[5:].removeprefix(" "))
        elif line == "data":
            parts.append("")
    if parts:
        events.append("\n".join(parts))
    return events


def _envelope(body: dict, *, stream: bool, errors: list[WireIssue]) -> None:
    for key in ("id", "model"):
        if not isinstance(body.get(key), str) or not body[key]:
            errors.append(WireIssue("envelope_field_invalid", f"response envelope: {key} must be a nonempty string"))
    if body.get("object") != ("chat.completion.chunk" if stream else "chat.completion"):
        errors.append(WireIssue("envelope_object_invalid", "response envelope: unexpected object type"))
    if type(body.get("created")) is not int or body["created"] < 0:
        errors.append(WireIssue("envelope_created_invalid", "response envelope: created must be a nonnegative integer"))


def _primary(reply: Reply) -> None:
    """Mirror candidate 0 onto the single-candidate fields the assertions read.

    Candidate 0 exists in every legal response, including n>1, so this is not a
    guess: checks that only make sense for one candidate stay on candidate 0 and
    the multi-candidate expectation reads `alternatives` directly.
    """
    slot = reply.alternatives.get(0)
    if slot is None:
        return
    reply.content = slot["content"]
    reply.reasoning = slot["reasoning"]
    reply.calls = slot["calls"]
    reply.finish_reason = slot["finish_reason"]


def parse_reply(status: int, text: str, *, stream: bool, headers: dict[str, str] | None = None,
                n: int = 1, protocol: ChatProtocol = KIMI) -> Reply:
    reply = Reply(status, text, headers=headers or {})
    if status != 200:
        return reply
    try:
        expected = max(n, 1)
        if not stream:
            body = _object(strict_json(text), "response")
            _envelope(body, stream=False, errors=reply.errors)
            choices = _list(body.get("choices"), "choices")
            if len(choices) != expected:
                raise ValueError(f"expected {expected} choice(s), observed {len(choices)}")
            for raw in choices:
                choice = _object(raw, "choice")
                index = choice.get("index")
                if type(index) is not int or not 0 <= index < expected:
                    raise ValueError(f"choice index {index!r} is outside 0..{expected - 1}")
                if index in reply.alternatives:
                    raise ValueError(f"choice index {index} repeated")
                message = _object(choice.get("message"), "message")
                if message.get("role") != "assistant":
                    reply.errors.append(WireIssue("message_role_invalid", "message.role must be assistant"))
                slot = reply.alternatives[index] = {"index": index, "role_seen": True, "frames": 1, "finish_count": 0,
                                                    "content": "", "reasoning": "", "calls": [], "finish_reason": None}
                slot["content"] = _text(message.get("content"), "content", reply.errors)
                if field := protocol.reasoning_field:
                    slot["reasoning"] = _text(message.get(field), field, reply.errors)
                if choice.get("usage") is not None:
                    slot["usage"] = choice["usage"]
                if protocol.reasoning_field and message.get("reasoning"):
                    # vLLM's native serializer writes `reasoning`. It is not the
                    # contract field; keep the name for the failure message.
                    reply.misplaced_reasoning = "reasoning"
                for call_index, call in enumerate(_list(message.get("tool_calls"), "tool_calls", optional=True)):
                    call = _object(call, "tool call")
                    function = _object(call.get("function"), "tool function")
                    if call.get("type") != "function":
                        reply.errors.append(WireIssue("tool_type_invalid", "tool_call.type must be function"))
                    slot["calls"].append({"id": _text(call.get("id"), "tool id", reply.errors),
                                          "name": _text(function.get("name"), "tool name", reply.errors),
                                          "arguments": _text(function.get("arguments"), "arguments", reply.errors),
                                          "index": call_index})
                slot["finish_reason"] = _text(choice.get("finish_reason"), "finish_reason", reply.errors) or None
                slot["finish_count"] = 1
                if slot["finish_reason"] is None:
                    reply.errors.append(WireIssue("finish_reason_missing", "missing finish_reason", "incomplete"))
                    reply.incomplete = True
            _primary(reply)
            _capture_usage(reply, body)
            return reply
        if headers is not None and "text/event-stream" not in reply.headers.get("content-type", "").lower():
            reply.errors.append(WireIssue("stream_content_type_invalid", "stream Content-Type must be text/event-stream"))
        slots: dict[int, dict[str, Any]] = {}
        summary_count = 0
        constants: dict[str, Any] = {}
        for payload in _sse_payloads(text):
            if reply.done:
                reply.errors.append(WireIssue("stream_data_after_done", "data after DONE"))
            if payload.strip() == "[DONE]":
                reply.done = True
                if not any(slot["finish_count"] for slot in slots.values()):
                    reply.errors.append(WireIssue("stream_done_before_finish", "DONE before finish frame"))
                continue
            chunk = _object(strict_json(payload), "chunk")
            _envelope(chunk, stream=True, errors=reply.errors)
            reply.chunks.append(chunk)
            for key in ("id", "model", "created"):
                if key in chunk:
                    if key in constants and chunk[key] != constants[key]:
                        reply.errors.append(WireIssue("stream_envelope_changed", f"stream {key} changed"))
                    constants[key] = chunk[key]
            choices = _list(chunk.get("choices"), "chunk choices")
            _capture_usage(reply, chunk)
            if not choices:
                summary_count += 1
                if (len(slots) != expected or not all(slot["finish_count"] for slot in slots.values())
                        or usage_of(chunk) is None):
                    reply.errors.append(WireIssue("stream_usage_order_invalid", "usage summary must follow finish and contain usage"))
                if summary_count > 1:
                    reply.errors.append(WireIssue("stream_usage_duplicate", "duplicate usage summary"))
                continue
            if len(choices) != 1:
                reply.errors.append(WireIssue("stream_choice_count_invalid", "expected one stream choice"))
            for raw in choices:
                choice = _object(raw, "choice")
                index = choice.get("index")
                if type(index) is not int or not 0 <= index < expected:
                    reply.errors.append(WireIssue("choice_index_invalid",
                                                  f"choice index must be an integer from 0 to {expected - 1}"))
                    continue
                slot = slots.setdefault(index, {"index": index, "role_seen": False, "frames": 0,
                                                "finish_count": 0, "content": "", "reasoning": "",
                                                "calls": [], "tool_map": {}, "finish_reason": None})
                if slot["finish_count"]:
                    reply.errors.append(WireIssue("stream_data_after_finish", "choice data after finish frame"))
                delta = _object(choice.get("delta"), "delta")
                if not slot["frames"] and delta.get("role") != "assistant":
                    reply.errors.append(WireIssue("stream_role_missing", "first delta.role must be assistant"))
                if slot["frames"] and "role" in delta:
                    reply.errors.append(WireIssue("stream_role_repeated", "role repeated after first delta"))
                slot["role_seen"] = slot["role_seen"] or delta.get("role") == "assistant"
                slot["frames"] += 1
                slot["content"] += _text(delta.get("content"), "delta.content", reply.errors)
                field = protocol.reasoning_field
                if field:
                    slot["reasoning"] += _text(delta.get(field), f"delta.{field}", reply.errors)
                    if delta.get("reasoning"):
                        reply.misplaced_reasoning = "reasoning"
                if field and sum(bool(delta.get(k)) for k in ("content", field, "tool_calls")) > 1:
                    reply.errors.append(WireIssue("stream_channels_overlap", "stream channels overlap in one delta"))
                if "finish_reason" not in choice:
                    reply.errors.append(WireIssue("stream_finish_field_missing", "stream choice missing finish_reason"))
                if choice.get("finish_reason") is not None:
                    slot["finish_count"] += 1
                    slot["finish_reason"] = _text(choice["finish_reason"], "finish_reason", reply.errors) or None
                    if choice["finish_reason"] == "":
                        reply.errors.append(WireIssue("stream_finish_reason_empty", "terminal finish_reason cannot be empty"))
                    if delta:
                        reply.errors.append(WireIssue("stream_finish_delta_invalid", "finish delta must be empty"))
                for call in _list(delta.get("tool_calls"), "tool_calls", optional=True):
                    call = _object(call, "tool delta")
                    ordinal = call.get("index")
                    if type(ordinal) is not int or ordinal < 0:
                        reply.errors.append(WireIssue("stream_tool_index_invalid", "tool delta missing nonnegative integer index"))
                        continue
                    first = ordinal not in slot["tool_map"]
                    tool = slot["tool_map"].setdefault(ordinal, {"id": "", "name": "", "arguments": "", "index": ordinal})
                    function = _object(call.get("function"), "tool function")
                    name = _text(function.get("name"), "tool name", reply.errors)
                    call_id = _text(call.get("id"), "tool id", reply.errors)
                    arguments = _text(function.get("arguments"), "arguments", reply.errors)
                    if "arguments" not in function or not isinstance(function["arguments"], str):
                        reply.errors.append(WireIssue("stream_arguments_type_invalid", "tool delta arguments must be a string"))
                    if first:
                        if not name or not call_id or call.get("type") != "function":
                            reply.errors.append(WireIssue("stream_tool_header_invalid", f"first tool delta {ordinal} needs id, function type and name"))
                        if arguments:
                            reply.errors.append(WireIssue("stream_first_arguments_invalid", "first tool delta arguments must be empty"))
                        tool.update(id=call_id, name=name)
                    else:
                        if call_id and call_id != tool["id"]:
                            reply.errors.append(WireIssue("stream_tool_id_changed", "tool call id changed"))
                        if name and name != tool["name"]:
                            reply.errors.append(WireIssue("stream_tool_name_changed", "tool call name changed"))
                        if set(call) - {"index", "function"} or set(function) - {"arguments"}:
                            reply.errors.append(WireIssue("stream_tool_continuation_invalid", "tool continuation must contain only index and arguments"))
                    tool["arguments"] += arguments
        for slot in slots.values():
            slot["calls"] = [slot["tool_map"][ordinal] for ordinal in sorted(slot["tool_map"])]
        reply.alternatives = slots
        total_finish = sum(slot["finish_count"] for slot in slots.values())
        # Official P0.16 keeps one finish per candidate; with n=1 that is the
        # original single-finish rule.
        short = [index for index in range(expected) if slots.get(index, {}).get("finish_count") != 1]
        if len(short) == 1 and expected == 1:
            observed = slots.get(0, {}).get("finish_count", 0)
            reply.errors.append(WireIssue("stream_finish_count_invalid", f"expected one finish frame, observed {observed}",
                                          "incomplete" if observed == 0 else "protocol"))
        elif short:
            detail = ", ".join(f"candidate {index}: {slots.get(index, {}).get('finish_count', 0)}" for index in short)
            reply.errors.append(WireIssue("stream_finish_count_invalid", f"each candidate needs one finish frame ({detail})",
                                          "incomplete" if total_finish == 0 else "protocol"))
        if not reply.done:
            reply.errors.append(WireIssue("stream_done_missing", "missing DONE marker", "incomplete"))
        if not slots:
            reply.errors.append(WireIssue("stream_empty", "empty SSE stream", "incomplete"))
        _primary(reply)
        reply.incomplete = total_finish == 0 or not reply.done
    except (ValueError, KeyError, IndexError, TypeError, AttributeError) as exc:
        reply.errors.append(WireIssue("response_malformed", f"malformed response: {type(exc).__name__}: {exc}"))
    return reply


def _tool_choice_finished(reply: Reply) -> bool:
    # The choice closes the arguments; DONE closes the SSE stream. Do not
    # infer finalized arguments from an invalid finish or a read failure.
    if reply.finish_reason != "tool_calls" or any(
        error.category == "transport" or error.code in {
            "stream_finish_delta_invalid", "stream_choice_count_invalid", "stream_data_after_finish",
            "stream_data_after_done", "response_utf8_invalid",
        } for error in reply.errors
    ):
        return False
    # When the SSE parse reaches its end, a valid tool finish either has DONE
    # or reports stream_done_missing at clean EOF. Keep that check explicit.
    return not reply.incomplete or (
        not reply.done and any(error.code == "stream_done_missing" for error in reply.errors)
    )


def _assert_tool_arguments(call, expect, index, selected, add):
    try:
        if not isinstance(call["arguments"], str) or not call["arguments"]:
            raise ValueError("missing JSON arguments")
        value = strict_json(call["arguments"])
        if not isinstance(value, dict):
            add("arguments_object_required", "generated tool arguments must be a JSON object", "object", value)
        if selected and "arguments_schema" in expect:
            for error in oracle_validator(expect["arguments_schema"]).iter_errors(value):
                add("arguments_schema_mismatch", error.message, error.validator_value, error.instance,
                    ["calls", index, "arguments", *error.absolute_path])
    except (ValueError, TypeError):
        add("arguments_json_invalid", "arguments are not a nonempty valid JSON string", actual=call.get("arguments"))
    if selected and "forbidden_arguments" in expect and call["arguments"] == expect["forbidden_arguments"]:
        add("arguments_history_repeated", "arguments repeat forbidden history")


def assert_reply(reply: Reply, expect: dict[str, Any], previous: list[Reply], *,
                 request: dict[str, Any] | None = None, protocol: ChatProtocol = KIMI) -> list[dict[str, Any]]:
    """Assert one reply against one expectation, or against a set of outcomes.

    Some official rows accept more than one legal outcome (P0.16 lets a vendor
    either reject n>1 or serve every candidate). `any_of` lists those outcomes;
    the row is met when one of them holds end to end. Reporting the closest
    branch keeps a real violation visible instead of collapsing to "no branch".
    """
    alternatives = expect.get("any_of")
    if not alternatives:
        return _assert_expectation(reply, expect, previous, request=request, protocol=protocol)
    attempts = [_assert_expectation(reply, branch, previous, request=request, protocol=protocol) for branch in alternatives]
    if any(not problems for problems in attempts):
        reply.matched_alternative = next(index for index, problems in enumerate(attempts) if not problems)
        return []
    # A legal rejection with no field attribution remains inconclusive even
    # when a different branch would have required a successful completion.
    for problems in attempts:
        if all(problem["code"] == "rejection_cause_unconfirmed" for problem in problems):
            return problems
    best = min(range(len(attempts)), key=lambda index: (
        alternatives[index]["status"] != reply.status, len(attempts[index])))
    return [issue("alternative_none_matched", "no accepted outcome for this requirement matched",
                  actual={"closest": best, "attempts": len(attempts)}, path=["expect", "any_of"]), *attempts[best]]


def _assert_multi_candidate(reply: Reply, count: int, add, protocol: ChatProtocol) -> None:
    """Official P0.16 structural rule: every candidate runs a whole sequence.

    Only structure is checked. Content length is a generation property, not a
    contract one, so an empty candidate is not itself a violation.
    """
    observed = sorted(reply.alternatives)
    if observed != list(range(count)):
        add("multi_candidate_count_mismatch", "each requested candidate needs its own response",
            list(range(count)), observed, ["response", "choices"])
        return
    for index in range(count):
        slot = reply.alternatives[index]
        path = ["response", "choices", index]
        if not slot.get("role_seen"):
            add("multi_candidate_role_missing", "each candidate opens with the assistant role",
                "assistant", None, [*path, "delta", "role"])
        finishes = slot.get("finish_count")
        if finishes != 1:
            add("multi_candidate_finish_invalid", "each candidate needs exactly one finish frame",
                1, finishes, [*path, "finish_reason"])
        elif slot.get("finish_reason") not in FINISH_REASONS | protocol.abnormal_endings:
            add("multi_candidate_finish_invalid", "candidate finish reason is outside the protocol",
                sorted(FINISH_REASONS | protocol.abnormal_endings), slot.get("finish_reason"),
                [*path, "finish_reason"])


def _identifies_parameter(error: dict, parameter: str) -> bool:
    """An unrelated 400 cannot demonstrate rejection of the parameter under test."""
    name = error.get("param")
    if name not in (None, "", "None"):
        return name == parameter
    # Some gateways drop param while retaining the validator's field path.
    return re.search(r"(?<![\w.])" + re.escape(parameter) + r"(?!\w|\.\w)", error["message"]) is not None


def _assert_expectation(reply: Reply, expect: dict[str, Any], previous: list[Reply], *,
                        request: dict[str, Any] | None = None, protocol: ChatProtocol = KIMI) -> list[dict[str, Any]]:
    problems = [issue("response_incomplete" if error.category == "incomplete" else "response_invalid", error.message,
                      actual={"code": error.code, "category": error.category}, path=["response", "errors", index])
                for index, error in enumerate(reply.errors)]
    def add(code: str, message: str, expected: Any = None, actual: Any = None, path=None) -> None:
        problems.append(issue(code, message, expected=expected, actual=actual, path=path))
    if reply.status != expect["status"]:
        add("http_status_mismatch", "HTTP status differs from contract", expect["status"], reply.status)
        return problems
    if expect.get("error_object"):
        try:
            error = strict_json(reply.raw)["error"]
            if not isinstance(error, dict) or not isinstance(error.get("message"), str):
                add("error_envelope_invalid", "error must contain a string message")
            elif (param := expect.get("error_parameter")) and not _identifies_parameter(error, param):
                add("rejection_cause_unconfirmed", "the rejection does not identify the parameter under test",
                    param, error.get("param"), ["response", "error", "param"])
        except (ValueError, TypeError, KeyError):
            add("error_envelope_invalid", "missing JSON error object")
    for name, rule in (expect.get("response_headers") or {}).items():
        raw = reply.headers.get(name)
        path = ["response", "headers", name]
        if raw is None:
            if rule.get("present"):
                add("response_header_missing", "required response header is absent", name, None, path)
            continue
        if rule.get("integer") and (type(raw) is not str or not raw.isdecimal()):
            add("response_header_invalid", "response header must be a nonnegative decimal integer", "decimal", raw, path)
            continue
        if target := rule.get("matches_usage"):
            usage = reply.usage or {}
            details = usage.get("prompt_tokens_details")
            expected = (details.get("cached_tokens") if isinstance(details, dict) else None) if target == "cached_tokens" else usage.get("prompt_tokens")
            if type(expected) is not int or not raw.isdecimal() or int(raw) != expected:
                add("response_header_mismatch", "response header differs from final usage", expected, raw, path)
    if (want_version := expect.get("http_version")) and reply.http_version != want_version:
        add("http_version_mismatch", "transport did not negotiate the required protocol",
            want_version, reply.http_version, ["response", "http_version"])
    if reply.status != 200:
        return problems
    if candidates := expect.get("multi_candidate"):
        _assert_multi_candidate(reply, candidates["n"], add, protocol)
        if (request and request.get("stream") and request.get("stream_options", {}).get("include_usage")
                and reply.done and not any(c.get("choices") == [] and isinstance(c.get("usage"), dict)
                                           for c in reply.chunks)):
            add("stream_usage_summary_missing", "multi-candidate stream requires a final usage summary")
        return problems
    if reply.finish_reason is not None and reply.finish_reason not in FINISH_REASONS | protocol.abnormal_endings:
        add("finish_reason_invalid", "finish reason is outside the selected protocol", sorted(FINISH_REASONS | protocol.abnormal_endings), reply.finish_reason)
    if reply.finish_reason in protocol.abnormal_endings:
        add("generation_interrupted", "wire ended with an abnormal finish reason; the contract is inconclusive", None, reply.finish_reason)
    for label, value in (("content", reply.content), ("reasoning_content", reply.reasoning)):
        if _suspect_text(value):
            add("utf8_replacement_char", f"{label} is not clean UTF-8 text", "no U+FFFD or lone surrogate", None, ["response", label])
    if reply.finish_reason == "length" and not expect.get("allow_truncation"):
        add("output_truncated", "output truncated: generation-dependent contract is inconclusive")
    uncertain = reply.finish_reason is None or (reply.finish_reason == "length" and not expect.get("allow_truncation")) or (reply.finish_reason == "content_filter" and expect.get("finish_reason") != "content_filter")
    if reply.finish_reason == "content_filter" and expect.get("finish_reason") != "content_filter":
        add("generation_filtered", "generation was filtered; task contract is inconclusive")
    stream_checks = expect.get("stream_checks")
    tool_choice_finished = bool(stream_checks) and _tool_choice_finished(reply)
    if stream_checks:
        if request is None or request.get("stream") is not True:
            raise ValueError("stream checks require the actual streaming request")
        problems.extend(check_stream(reply.chunks, reply.calls, request, stream_checks,
                                     complete=not uncertain and not reply.incomplete, done=reply.done,
                                     tool_choice_finished=tool_choice_finished))
    if expect.get("no_marker_leak") and any(marker in reply.content for marker in protocol.markers):
        add("marker_leaked", "structural marker leaked into content")
    if expect.get("reasoning") is False and (reply.reasoning or reply.misplaced_reasoning):
        add("reasoning_presence_mismatch", "disabled reasoning was emitted", False, True)
    # A counting channel that reports reasoning tokens proves the model reasoned
    # even when no reasoning string is visible; a missing reasoning_content must
    # never be read as "thinking was off".
    if expect.get("reasoning") is False:
        # A final zero cannot erase a positive count in an earlier SSE frame.
        for usage in _reported_usages(reply):
            details = usage.get("completion_tokens_details") if isinstance(usage, dict) else None
            counted = details.get("reasoning_tokens") if isinstance(details, dict) else None
            if type(counted) is int and counted > 0:
                add("reasoning_disabled_ineffective",
                    "disabled thinking still generated reasoning tokens", 0, counted,
                    ["usage", "completion_tokens_details", "reasoning_tokens"])
                break
            if expect.get("usage_details") and usage is not reply.usage and (type(counted) is not int or counted < 0):
                add("usage_details_invalid", "a reported reasoning counter is missing or invalid", actual=counted,
                    path=["usage", "completion_tokens_details", "reasoning_tokens"])
                break
    if expect.get("tools") == "none" and reply.calls:
        add("tool_call_forbidden", "tool_choice none returned calls", 0, len(reply.calls))
    for index, call in enumerate(reply.calls):
        if "tool_names" in expect and call.get("name") not in expect["tool_names"]:
            add("tool_name_undeclared", "undeclared/unexpected tool", expect["tool_names"], call.get("name"), ["calls", index, "name"])
    # Keep completion-dependent checks gated, except for finalized tool
    # arguments when the normal tool finish arrived before a clean SSE EOF.
    if uncertain or (stream_checks and reply.incomplete):
        if tool_choice_finished:
            for index, call in enumerate(reply.calls):
                _assert_tool_arguments(call, expect, index, index == 0 or not expect.get("first_call_only"), add)
        return problems
    if expect.get("finish_reason") and reply.finish_reason != expect["finish_reason"]:
        add("finish_reason_mismatch", "finish reason differs", expect["finish_reason"], reply.finish_reason)
    if expect.get("public_turn") and not (reply.content.strip() or reply.calls):
        add("public_turn_empty", "empty public turn")
    if expect.get("tools") == "required" and not reply.calls:
        add("tool_call_missing", "required tool call missing")
    if "max_calls" in expect and len(reply.calls) > expect["max_calls"]:
        add("tool_call_count_exceeded", "too many tool calls", expect["max_calls"], len(reply.calls))
    if expect.get("reasoning") is True and not reply.reasoning:
        if reply.misplaced_reasoning:
            add("reasoning_channel_field_missing",
                "reasoning text arrived on a non-contract field; the contract channel is delta.reasoning_content",
                "reasoning_content", reply.misplaced_reasoning, ["response", "reasoning_content"])
        else:
            add("reasoning_presence_mismatch", "reasoning presence differs from contract", True, False)
    if expect.get("stream_shape") and not reply.chunks:
        add("stream_empty", "stream response has no parsed chunks")
    for value in expect.get("content_contains", []):
        if value not in reply.content:
            add("content_literal_missing", "content missing requested literal", value, reply.content)
    if "content_numbers" in expect:
        # Compare whole numbers, in order, in public content only. A longer
        # number containing the requested digits is not an exact recall.
        numbers = re.findall(r"[+-]?\d+(?:\.\d+)?", reply.content)
        if numbers != expect["content_numbers"]:
            add("content_numbers_mismatch", "public answer differs from the required number sequence",
                expect["content_numbers"], numbers, ["response", "content"])
    ids = [call.get("id") for call in reply.calls]
    if any(not call_id for call_id in ids) or len(set(ids)) != len(ids):
        add("tool_id_invalid", "tool call ids are empty or duplicated", "unique nonempty ids", ids)
    if bool(reply.calls) != (reply.finish_reason == "tool_calls"):
        add("tool_finish_mismatch", "calls and tool_calls finish reason disagree")
    for index, call in enumerate(reply.calls):
        if not call.get("name"):
            add("tool_name_empty", "empty tool name", actual=call.get("name"), path=["calls", index, "name"])
    for index, call in enumerate(reply.calls):
        selected = index == 0 or not expect.get("first_call_only")
        _assert_tool_arguments(call, expect, index, selected, add)
        if selected and "id_min_suffix" in expect:
            match = re.fullmatch(r".+_(\d+)", call.get("id") or "")
            if not match or int(match.group(1)) < expect["id_min_suffix"]:
                add("tool_id_history_mismatch", "tool id suffix did not continue history", expect["id_min_suffix"], call.get("id"))
    if expect.get("content_json") or "content_schema" in expect or expect.get("no_empty_key"):
        try:
            value = strict_json(reply.content)
            if expect.get("content_json") == "object" and not isinstance(value, dict):
                add("content_object_required", "content is not a JSON object", "object", value)
            if expect.get("no_empty_key") and isinstance(value, dict) and "" in value:
                add("content_empty_key", "empty-key regression")
            if "content_schema" in expect:
                for error in oracle_validator(expect["content_schema"]).iter_errors(value):
                    add("content_schema_mismatch", error.message, error.validator_value, error.instance, ["content", *error.absolute_path])
        except (ValueError, TypeError):
            add("content_json_invalid", "content is not valid JSON", actual=reply.content)
    if any(key in expect for key in ("usage", "usage_details", "max_completion_tokens", "prompt_tokens", "same_prompt_as", "minimum_prompt_delta")):
        usage = reply.usage or {}
        for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
            if type(usage.get(key)) is not int or usage[key] < 0:
                add("usage_value_invalid", f"usage.{key} missing or not a nonnegative integer", "nonnegative integer", usage.get(key), ["usage", key])
        if all(type(usage.get(key)) is int for key in ("prompt_tokens", "completion_tokens", "total_tokens")) and usage["total_tokens"] != usage["prompt_tokens"] + usage["completion_tokens"]:
            add("usage_total_mismatch", "usage total != prompt + completion")
        if "max_completion_tokens" in expect and type(usage.get("completion_tokens")) is int and usage["completion_tokens"] > expect["max_completion_tokens"]:
            cap = expect["max_completion_tokens"]
            details = usage.get("completion_tokens_details")
            reasoning = details.get("reasoning_tokens") if isinstance(details, dict) else None
            # Some contracts charge the opening channel to very short completions.
            # Never subtract a guessed number of tokens or certify a cap from this count.
            if (expect.get("completion_accounting") == "pending_channel_prefix"
                    and reply.finish_reason == "length" and type(reasoning) is int and reasoning == cap
                    and reply.reasoning and not reply.content and not reply.calls):
                add("generation_cap_unconfirmed", "reported completion may include channel tokens",
                    cap, {"completion_tokens": usage["completion_tokens"], "reasoning_tokens": reasoning},
                    ["usage", "completion_tokens"])
            else:
                add("completion_cap_exceeded", "completion usage exceeds selected output cap", cap, usage["completion_tokens"])
        if "prompt_tokens" in expect:
            actual = usage.get("prompt_tokens")
            lower = expect["prompt_tokens"]
            upper = lower + expect.get("prompt_tokens_max_extra", 0)
            if type(actual) is not int or not lower <= actual <= upper:
                add("prompt_tokens_mismatch", "prompt token count differs",
                    lower if lower == upper else [lower, upper], actual, ["usage", "prompt_tokens"])
        if expect.get("usage_details"):
            for group, key, total in (("prompt_tokens_details", "cached_tokens", "prompt_tokens"),
                                      ("completion_tokens_details", "reasoning_tokens", "completion_tokens")):
                details = usage.get(group)
                value = details.get(key) if isinstance(details, dict) else None
                if type(value) is not int or value < 0 or (type(usage.get(total)) is int and value > usage[total]):
                    add("usage_details_invalid", f"usage.{group}.{key} missing or out of bounds", actual=value, path=["usage", group, key])
        if "same_prompt_as" in expect:
            index = expect["same_prompt_as"]
            if index >= len(previous) or previous[index].status != 200 or type((previous[index].usage or {}).get("prompt_tokens")) is not int:
                add("prompt_comparison_unavailable", "previous step lacks valid usage")
            elif (previous[index].usage or {})["prompt_tokens"] != usage.get("prompt_tokens"):
                add("prompt_parity_mismatch", "equivalent requests have different prompt_tokens", previous[index].usage["prompt_tokens"], usage.get("prompt_tokens"))
        if "minimum_prompt_delta" in expect:
            before = (previous[-1].usage or {}).get("prompt_tokens") if previous else None
            after = usage.get("prompt_tokens")
            if type(before) is not int or type(after) is not int or after - before < expect["minimum_prompt_delta"]:
                add("prompt_delta_mismatch", "prompt token delta below minimum", expect["minimum_prompt_delta"], None if type(before) is not int or type(after) is not int else after - before)
    return problems


class CapabilityClient:
    def __init__(self, service: ServiceAccess, *, timeout: float = 120, protocol: ChatProtocol = KIMI):
        self.protocol = protocol
        self.service = service
        self.timeout = timeout

    def call(self, request: dict[str, Any], *, transport: dict[str, Any] | None = None) -> Reply:
        return asyncio.run(self._call(request, transport=transport))

    async def _call(self, request: dict[str, Any], *, transport: dict[str, Any] | None = None) -> Reply:
        status, headers, data = None, {}, bytearray()
        reply_http_version: str | None = None
        transport_error = None
        started = datetime.now(timezone.utc).isoformat()
        start_clock, first_byte = time.monotonic(), None
        try:
            async with asyncio.timeout(self.timeout):
                options = transport or {}
                # P1.20 is a transport row: it can only be judged if the client
                # actually offers HTTP/2 and a compressed body.
                async with httpx.AsyncClient(timeout=self.timeout, follow_redirects=False,
                                             http2=bool(options.get("http2"))) as client:
                    headers = {**self.service.headers, "Authorization": f"Bearer {self.service.credential()}"}
                    body: dict[str, Any] = {"json": request}
                    if options.get("gzip"):
                        headers["Content-Encoding"] = "gzip"
                        headers["Content-Type"] = "application/json"
                        body = {"content": gzip.compress(json.dumps(request).encode("utf-8"))}
                    async with client.stream("POST", self.service.base_url + self.protocol.endpoint,
                                             headers=headers, **body) as response:
                        status = response.status_code
                        reply_http_version = response.http_version
                        headers = safe_response_headers(dict(response.headers), self.protocol)
                        async for chunk in response.aiter_bytes():
                            if first_byte is None:
                                first_byte = time.monotonic() - start_clock
                            remaining = MAX_RESPONSE_BYTES - len(data)
                            data.extend(chunk[:remaining])
                            if len(chunk) > remaining:
                                transport_error = WireIssue("response_byte_limit", "response byte limit exceeded", "transport")
                                break
        except (httpx.HTTPError, TimeoutError) as exc:
            transport_error = WireIssue("transport_failed", type(exc).__name__, "transport")
        invalid_utf8 = []
        try:
            text = data.decode("utf-8", errors="strict")
        except UnicodeDecodeError as exc:
            invalid_utf8.append({"start": exc.start, "end": exc.end, "bytes_hex": bytes(data[exc.start:exc.end]).hex()})
            text = data.decode("utf-8", errors="replace")  # Display only, never a valid wire pass.
        requested = request.get("n")
        count = requested if type(requested) is int and requested >= 1 else 1
        reply = parse_reply(status, text, stream=bool(request.get("stream")), headers=headers,
                            n=count, protocol=self.protocol) if status is not None else Reply(None)
        reply.http_version = reply_http_version
        reply.raw_bytes_sha256 = hashlib.sha256(data).hexdigest()
        reply.invalid_utf8 = invalid_utf8
        reply.timing = {"started_at": started, "ended_at": datetime.now(timezone.utc).isoformat(),
                        "elapsed_seconds": time.monotonic() - start_clock, "first_byte_seconds": first_byte,
                        "received_bytes": len(data)}
        if invalid_utf8:
            reply.errors.append(WireIssue("response_utf8_invalid", "response encoding: invalid UTF-8 bytes"))
        if transport_error:
            reply.errors.append(transport_error)
            reply.incomplete = True
        return reply


def _outcome(reply: Reply, expect: dict[str, Any], problems: list[dict[str, Any]], *, protocol: ChatProtocol = KIMI) -> tuple[str, str | None]:
    failure = service_failure(reply.status, reply.raw, reply.errors)
    if failure in {"service_invalid", "quota_exhausted"}:
        return "service_invalid", failure
    if failure:
        # Observing a server crash instead of a contractually expected 4xx is
        # a failed robustness contract, not a model-quality failure.
        statuses = [branch["status"] for branch in expect.get("any_of") or [expect]]
        if failure == "service_unavailable" and any(400 <= status < 500 for status in statuses):
            return "failed", failure
        return "execution_invalid", failure
    uncertain = reply.incomplete or reply.finish_reason in protocol.abnormal_endings or (reply.finish_reason == "length" and not expect.get("allow_truncation") and expect.get("finish_reason") != "length") or (reply.finish_reason == "content_filter" and expect.get("finish_reason") != "content_filter")
    unconfirmed = {"stream_scenario_unobserved", "rejection_cause_unconfirmed", "generation_cap_unconfirmed"}
    missing_witness = any(problem["code"] in unconfirmed for problem in problems)
    incomplete_codes = {"response_incomplete", "output_truncated", "generation_filtered", "generation_interrupted"} | unconfirmed
    if (uncertain or missing_witness) and all(problem["code"] in incomplete_codes for problem in problems):
        return "inconclusive", None
    return ("failed" if problems else "passed"), None


def _suite_row(report: dict[str, Any]) -> dict[str, Any]:
    """The relayed fields of one vendor suite report. Never a derived verdict."""
    return {"suite": report.get("suite"), "status": report.get("status"), "mode": report.get("mode"),
            "revision": report.get("revision"), "counts": report.get("counts"),
            "official": report.get("official"), "collected": report.get("collected"),
            "comparable": report.get("comparable"), "match": report.get("match"),
            "breakdown": report.get("breakdown"),
            **{key: report[key] for key in ("baseline", "baseline_state", "baseline_match", "pytest_status", "k3_workers",
                                          "focus", "http", "collection", "inputs", "environment", "parameter_matrix") if key in report},
            **({"provenance": report["provenance"]} if report.get("provenance") else {})}


def run_plan(plan: dict[str, Any], service: ServiceAccess, *, max_requests: int,
             root: Path | None = None, timeout: float = 120, allow_opt_in: bool = False,
             max_output_tokens: int | None = None,
             suite_reports: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    root = root or workspace_root()
    if type(max_requests) is not int or max_requests < 0:
        raise ConfigError("request_budget_invalid", "max_requests must be a nonnegative integer")
    if not math.isfinite(timeout) or timeout <= 0:
        raise ConfigError("timeout_invalid", "timeout must be finite and positive")
    if plan["model"] != service.model_family:
        raise ConfigError("model_mismatch", "service model_family does not match plan")
    check_output_budget(plan, max_output_tokens)
    opt_in = [case["id"] for case in plan["cases"] if "opt_in" in case.get("tags", []) and not case["missing_requirements"]]
    if opt_in and not allow_opt_in:
        raise ConfigError("opt_in_ack_required", "selected opt-in cases require --allow-opt-in: " + ", ".join(opt_in))
    expected_count = plan["repeat"] * sum(1 for case in plan["cases"] if not case["missing_requirements"]
                                          for _ in iter_case_steps(case, 1))
    if expected_count != plan["request_budget"]:
        raise ConfigError("plan_invalid", "request budget differs from executable plan")
    if expected_count > max_requests:
        raise ConfigError("request_budget_exceeded", f"plan needs {expected_count} requests; ceiling is {max_requests}")
    wire = plan.get("contract_authority", {}).get("stream_protocol")
    protocol = resolve_protocol(wire) if wire else None
    token_parameter(protocol)  # Configuration errors must fail before endpoint traffic.
    if expected_count and not service.credential():
        raise ConfigError("credential_missing", f"set {service.api_key_env}")
    if plan.get("kind") == "endpoint_plan":
        prepared = verify_plan(plan, service, root=root)
        if timeout != plan["execution"]["timeout_seconds"] or max_requests > plan["execution"]["max_requests"]:
            raise ConfigError("plan_override_invalid", "execution limits cannot expand or differ from the frozen plan")
    else:
        prepared = prepare_steps(plan, service, root)
    suite_results: dict[str, dict[str, Any]] = {}
    if suite_reports:
        from .suite import verify_suite_binding

        profile = load_profile(plan["model"], root)
        enabled = profile["contract"]["suites"]
        for supplied in suite_reports:
            name = supplied.get("suite")
            if (supplied.get("kind") != "official_suite" or name not in enabled or name in suite_results
                    or not plan.get("contract") or supplied.get("contract") != plan["contract"]
                    or supplied.get("service_sha256") != canonical_hash(service.public_dict())):
                raise ConfigError("official_suite_report_invalid", "suite needs a unique matching contract and target")
            validate_contract(supplied, "official-suite.schema.json")
            verify_suite_binding(supplied, service, profile, root)
            suite_results[name] = supplied
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    directory = results_root(root) / plan["model"] / f"{stamp}-{os.urandom(4).hex()}"
    directory.mkdir(parents=True, exist_ok=False)
    credential = service.credential()

    def save(name: str, value: Any) -> str:
        # Preserve escaped surrogate evidence without failing to write the report.
        text = json.dumps(redact(value, credential), ensure_ascii=False, indent=2) + "\n"
        data = text.encode("utf-8", errors="backslashreplace")
        (directory / name).write_bytes(data)
        return hashlib.sha256(data).hexdigest()

    save("plan.json", plan)
    save("service-access.json", service.public_dict())
    results = [{"id": case["id"], "capability": case["capability"], "status": "contract_unknown" if any(value.endswith(":unknown") for value in case["missing_requirements"]) else "unsupported",
                "role": case.get("role", "gate"), "stage": case["stage"], "obligation": case.get("obligation", "required"),
                "problems": [issue("requirement_missing", "case not applicable", actual=value) for value in case["missing_requirements"]], "knowledge": case["knowledge"],
                "likely_components": case["likely_components"], "source": case["source"],
                "locator": {"file": case.get("file", ""), "line": case.get("line", 1)}}
               for case in plan["cases"] if case["missing_requirements"]]
    client = CapabilityClient(service, timeout=timeout, protocol=protocol) if protocol else None
    actual_requests, stop_reason = 0, None
    histories: dict[tuple[str, int, int], list[Reply]] = {}
    sent_requests: dict[tuple[str, int, int], list[dict]] = {}
    outcomes: dict[tuple[str, int, int], list[str]] = {}
    for unit in prepared:
        if client is None or protocol is None:
            raise ConfigError("contract_unknown", "execution requires a bound wire protocol")
        case, repeat, group, index = unit.case, unit.repeat, unit.group, unit.step_index
        mode, step, request, expect = unit.mode, unit.step, unit.request, unit.expect
        result = {"id": case["id"], "capability": case["capability"], "repeat": repeat,
                  "group": group, "mode": mode, "step": index, "problems": [], "likely_components": case["likely_components"],
                  "role": case.get("role", "gate"), "stage": case["stage"], "obligation": case.get("obligation", "required"),
                  "knowledge": case["knowledge"], "source": case["source"],
                  "locator": {"file": case.get("file", ""), "line": case.get("line", 1)}}
        evidence_name = f"{case['id']}-{repeat}-{group}-{mode}-{index}.json"
        if stop_reason or actual_requests >= max_requests:
            stop_reason = stop_reason or "request_budget_exceeded"
            result.update(status="not_run", problems=[issue("execution_stopped", "not run after a previous failure", actual=stop_reason)])
            results.append(result)
            continue
        reply, request_sent = None, False
        template_hash = canonical_hash(request)
        key = (case["id"], repeat, group)
        history = histories.setdefault(key, [])
        requests = sent_requests.setdefault(key, [])
        statuses_before = outcomes.setdefault(key, [])
        try:
            if "continue_from" in step:
                previous_index = step["continue_from"]["step"]
                if previous_index >= len(statuses_before) or statuses_before[previous_index] not in {"passed", "observed"}:
                    raise ConfigError("scenario_dependency_invalid", "previous scenario step did not pass")
                request = bind_request(request, step["continue_from"], history, requests)
            actual_requests += 1
            request_sent = True
            reply = client.call(request, transport=step.get("transport"))
            problems = assert_reply(reply, expect, history, request=request, protocol=protocol)
            status, failure = _outcome(reply, expect, problems, protocol=protocol)
            if status == "passed" and case.get("role") == "observation":
                status = "observed"
            history.append(reply)
            requests.append(request)
            statuses_before.append(status)
            result.update(status=status, problems=problems, failure_class=failure)
            if failure:
                stop_reason = failure
        except ConfigError as exc:
            # A failed dependency only blocks that turn, not unrelated scenarios.
            if request_sent:
                stop_reason = "runner_error"
            history.append(reply if reply is not None else Reply(None))
            requests.append(request)
            statuses_before.append("execution_invalid" if request_sent else "not_run")
            result.update(status="execution_invalid" if request_sent else "not_run", failure_class=exc.code, problems=[issue(exc.code, str(exc))])
        except Exception as exc:
            stop_reason = "runner_error"
            result.update(status="execution_invalid", failure_class="runner_error",
                          problems=[issue("runner_error", f"runner error: {type(exc).__name__}: {exc}")])
        result["evidence"] = evidence_name
        evidence = redact({"schema_version": SCHEMA_VERSION, "kind": "endpoint_evidence", "request": request,
                           "response": asdict(reply) if reply is not None else None, "expect": expect,
                           "result": result, "request_sha256": canonical_hash(request), "request_sent": request_sent,
                           "template_request_sha256": template_hash, "binding_sha256": canonical_hash(step.get("continue_from"))}, credential)
        validate_contract(evidence, "evidence.schema.json")
        # Bind the redacted receipt, including correlation headers, to this run.
        result["evidence_sha256"] = save(evidence_name, evidence)
        results.append(result)
    statuses = {result["status"] for result in results}
    status = next((value for value in ("service_invalid", "execution_invalid", "failed") if value in statuses), None)
    status = status or ("incomplete" if statuses & {"inconclusive", "unsupported", "contract_unknown", "not_run"} else "observed" if "observed" in statuses else "passed")
    documents = plan.get("documents") or []
    rollup = None
    if documents:
        from .requirements import load_documents

        rollup = item_summary(load_documents(plan["model"], root=root), plan["cases"], results,
                              suite_results)
    signatures = scenario_bindings(plan, prepared)
    report = redact({"schema_version": SCHEMA_VERSION, "kind": "endpoint_report",
                     **({"producer": plan["producer"], "scenario_inputs": signatures} if signatures else {}),
                     "status": status, "model": plan["model"], "run_dir": str(directory),
                     "plan_sha256": plan.get("plan_sha256"), "target": service.public_dict(), "repeat": plan["repeat"],
                     **({"contract": plan["contract"]} if "contract" in plan else {}),
                     "engine": {"repos": [{"repo": target.get("repo", ""), "branch": target.get("branch") or "",
                                           "commit": target.get("commit") or ""}
                                          for target in service.source_targets],
                                "recorded": bool(service.source_targets),
                                "note": "Caller-declared engine revision, not verified against the running service."},
                     "gate_summary": {**gate_summary(plan["cases"], results, plan["repeat"],
                                                       rollup["items"] if rollup else None),
                                      **({"items": rollup["gate"]} if rollup else {})},
                     "items": rollup["items"] if rollup else [],
                     "summary": summarize(rollup["items"] if rollup else [], results, plan.get("selection"), stop_reason),
                     "official_suites": [_suite_row(report) for report in suite_results.values()],
                     "scenario_sha256": {case["id"]: (canonical_hash(signatures[case["id"]]) if signatures
                                                       else scenario_identity(case, plan)) for case in plan["cases"]},
                     "stop_reason": stop_reason, "planned_requests": expected_count, "actual_requests": actual_requests,
                     "results": results, "disclaimer": "Capability regression evidence; not a model-quality benchmark or vendor acceptance."}, credential)
    validate_contract(report, "report.schema.json")
    save("report.json", report)
    lines = [f"# Capability regression · {plan['model']}", "", f"Status: **{status}**", f"Requests: {actual_requests}/{expected_count}", "", report["disclaimer"], ""]
    if "contract" in report:
        c = report["contract"]
        lines.extend([f"Contract `{c['vendor']}/{c['release']}@{c['revision']}` via `{c['protocol']}`",
                      f"Contract SHA-256 `{c['sha256']}`", ""])
    lines.extend(evidence_lines(report))
    lines.extend(summary_lines(report["summary"]))
    lines.extend(["", "## Unit receipts", ""])
    for result in report["results"]:
        lines.append(f"- {result['id']} ({result.get('mode', 'not executed')}): **{result['status']}**")
        lines.extend(f"  - {problem['code']}: {problem['message']}" for problem in result["problems"])
        if result.get("evidence"):
            lines.append(f"  - [evidence]({result['evidence']})")
        lines.append(f"  - Case: {result['locator']['file']}:{result['locator']['line']}")
        lines.append("  - Components: " + ", ".join(result["likely_components"]))
        lines.append("  - Knowledge: " + ", ".join(result["knowledge"]))
    (directory / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return report
