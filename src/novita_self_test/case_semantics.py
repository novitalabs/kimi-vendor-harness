"""Cross-field checks for local test specifications, not model behavior guesses."""
from __future__ import annotations

from .config import ConfigError


def _validate_stream_checks(expect: dict, request: dict, mode: str) -> None:
    checks = expect.get("stream_checks")
    if not checks:
        return
    if mode != "stream" or expect["status"] != 200:
        raise ConfigError("case_invalid", "stream_checks require a successful stream step", path=["expect", "stream_checks"])
    options = request.get("stream_options", {"include_usage": True})
    if not isinstance(options, dict):
        raise ConfigError("case_invalid", "stream_options must be an object", path=["request", "stream_options"])
    if "internal_content" in checks and options.get("include_internal_content") is not True:
        raise ConfigError("case_invalid", "internal_content checks require include_internal_content=true", path=["request", "stream_options"])
    if "include_usage" in options and type(options["include_usage"]) is not bool:
        raise ConfigError("case_invalid", "include_usage must be a boolean", path=["request", "stream_options", "include_usage"])
    if checks.get("no_usage_summary") and (options.get("include_usage") is True or checks.get("usage")):
        raise ConfigError("case_invalid", "no_usage_summary must run without requested usage and separately from usage checks", path=["expect", "stream_checks"])
    if checks.get("logprobs"):
        if "logprobs" in request and type(request["logprobs"]) is not bool:
            raise ConfigError("case_invalid", "logprobs must be a boolean", path=["request", "logprobs"])
        if "top_logprobs" in request:
            count = request["top_logprobs"]
            if request.get("logprobs") is not True or type(count) is not int or not 0 <= count <= 20:
                raise ConfigError("case_invalid", "top_logprobs requires logprobs=true and an integer count from 0 to 20", path=["request", "top_logprobs"])
    needs_tools = (any(key in checks for key in ("channel_exclusivity", "no_content_after_tools", "tool_argument_streaming", "tool_history"))
                   or "tool_calls" in checks.get("internal_content", []))
    if needs_tools and request.get("tool_choice") != "required":
        raise ConfigError("case_invalid", "selected stream checks need required tool calls", path=["request", "tool_choice"])


def validate_step(step: dict, request: dict, *, mode: str | None = None) -> None:
    if step.get("omit_stream_parameter") and mode == "stream":
        raise ConfigError("case_invalid", "streaming requires an explicit stream flag", path=["omit_stream_parameter"])
    if step.get("omit_token_parameter") and "token_parameter" in step:
        raise ConfigError("case_invalid", "cannot pin and omit the token parameter", path=["token_parameter"])
    kwargs = request.get("chat_template_kwargs")
    raw_controls = {"thinking", "enable_thinking", "reasoning_effort", "thinking_effort"}
    if "thinking" in step and (raw_controls.intersection(request)
                               or isinstance(kwargs, dict) and (raw_controls | {"keep"}).intersection(kwargs)):
        raise ConfigError("case_invalid", "canonical thinking cannot be combined with raw fields", path=["thinking"])
    if step.get("thinking") is True and not step.get("effort"):
        raise ConfigError("case_invalid", "canonical thinking=true requires an explicit verified effort", path=["effort"])
    if "effort" in step and (not step.get("thinking") or step["effort"] == "none"):
        raise ConfigError("case_invalid", "effort requires thinking=true and a non-none effort", path=["effort"])
    if "thinking_keep" in step and step.get("thinking") is not True:
        raise ConfigError("case_invalid", "thinking_keep requires canonical thinking=true", path=["thinking_keep"])
    expect = step.get("expect", {"status": 200})
    # An any_of step is several complete expectations; each branch is checked on
    # its own so a broken branch cannot hide behind a working one.
    for branch in expect.get("any_of") or [expect]:
        if mode is not None:
            _validate_stream_checks(branch, request, mode)
        if branch.get("multi_candidate"):
            requested = request.get("n")
            if type(requested) is not int or requested != branch["multi_candidate"]["n"]:
                raise ConfigError("case_invalid", "multi_candidate must match request n",
                                  path=["expect", "multi_candidate", "n"])
        if "error_parameter" in branch and not (400 <= branch["status"] < 500 and branch.get("error_object")):
            raise ConfigError("case_invalid", "error_parameter requires a 4xx error_object expectation",
                              path=["expect", "error_parameter"])
        if "content_numbers" in branch and branch["status"] != 200:
            raise ConfigError("case_invalid", "content_numbers requires a successful reply", path=["expect", "content_numbers"])
        if "prompt_tokens_max_extra" in branch and not (branch["status"] == 200 and "prompt_tokens" in branch):
            raise ConfigError("case_invalid", "prompt_tokens_max_extra requires a successful prompt_tokens check",
                              path=["expect", "prompt_tokens_max_extra"])
        if branch["status"] != 200:
            continue  # Preserve raw malformed/alias rejection probes.
        _validate_success_expectation(branch, step, request)


def _validate_success_expectation(expect: dict, step: dict, request: dict) -> None:
    choice = request.get("tool_choice")
    if choice in ("required", "none") and expect.get("tools", choice) != choice:
        raise ConfigError("case_invalid", "expect.tools contradicts request.tool_choice", path=["expect", "tools"])
    finish = expect.get("finish_reason")
    tools = expect.get("tools", choice)
    if (tools == "required" and finish not in (None, "tool_calls", "length", "content_filter")) or (tools == "none" and finish == "tool_calls"):
        raise ConfigError("case_invalid", "finish_reason contradicts tool-choice expectation", path=["expect", "finish_reason"])
    if finish is not None and finish not in {"stop", "length", "tool_calls", "content_filter"}:
        raise ConfigError("case_invalid", "unknown expected finish_reason", path=["expect", "finish_reason"])
    raw_thinking = request.get("thinking")
    # Disabled Kimi thinking ignores effort, including an outer fallback.
    disabled = (step.get("thinking") is False
                or "thinking" not in request and request.get("reasoning_effort") == "none"
                or isinstance(raw_thinking, dict) and raw_thinking.get("type") == "disabled")
    stream = expect.get("stream_checks", {})
    if disabled and (expect.get("reasoning") is True or stream.get("reasoning_delta") or stream.get("thinking_boundary")):
        raise ConfigError("case_invalid", "reasoning expectation contradicts disabled thinking", path=["expect", "reasoning"])
    global_tools = request.get("tools", [])
    if not isinstance(global_tools, list):
        raise ConfigError("case_invalid", "successful request tools must be an array", path=["request", "tools"])
    declarations = list(global_tools)
    for message in request.get("messages", []):
        if not isinstance(message, dict):
            raise ConfigError("case_invalid", "successful request messages must be objects", path=["request", "messages"])
        tools = message.get("tools", [])
        if not isinstance(tools, list):
            raise ConfigError("case_invalid", "dynamic tools must be an array", path=["request", "messages"])
        declarations.extend(tools)
    try:
        functions = {tool["function"]["name"]: tool["function"] for tool in declarations}
    except (KeyError, TypeError) as exc:
        raise ConfigError("case_invalid", "successful request tool declarations need function/name", path=["request", "tools"]) from exc
    if any(not isinstance(name, str) or not name for name in functions):
        raise ConfigError("case_invalid", "declared names must be nonempty strings", path=["request", "tools"])
    names = expect.get("tool_names", list(functions))
    if set(names) - functions.keys():
        raise ConfigError("case_invalid", "oracle names an undeclared tool", path=["expect", "tool_names"])
    if choice == "required" and not functions:
        raise ConfigError("case_invalid", "successful required-tool request needs declared tools", path=["request", "tools"])
    # Schemas may intentionally express stronger or narrower diagnostics. Do not
    # confuse different bytes/annotations with a proof of semantic contradiction.
    root_type = expect.get("arguments_schema", {}).get("type")
    if root_type and "object" not in (root_type if isinstance(root_type, list) else [root_type]):
        raise ConfigError("case_invalid", "arguments oracle excludes the required object root", path=["expect", "arguments_schema", "type"])


def validate_role(case: dict) -> None:
    if (case["role"] == "observation") != (case["determinism"] == "observation"):
        raise ConfigError("case_invalid", "observation role and determinism must agree", path=["role"])
