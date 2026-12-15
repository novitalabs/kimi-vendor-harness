"""Local request compilation shared by planning and execution; never sends traffic."""
from __future__ import annotations

import copy
import os
from pathlib import Path
from typing import NamedTuple

from .case_catalog import iter_case_steps, read_request
from .case_semantics import validate_step
from .config import ConfigError, ServiceAccess, canonical_hash
from .protocols import KIMI, ChatProtocol, check_mode, resolve_protocol

MAX_RESPONSE_BYTES = 16 * 1024 * 1024


class PreparedStep(NamedTuple):
    case: dict
    repeat: int
    group: int
    step_index: int
    mode: str
    step: dict
    request: dict
    expect: dict


def token_parameter(protocol: ChatProtocol | None = KIMI) -> str:
    key = protocol.token_field_env if protocol else None
    fallback = os.environ.get(key, "max_tokens") if key else "max_tokens"
    value = os.environ.get("NVST_TOKEN_PARAM", fallback)
    if value not in {"max_tokens", "max_completion_tokens"}:
        raise ConfigError("token_parameter_invalid", "use max_tokens or max_completion_tokens")
    return value


def materialize_step(step: dict, case: dict, service: ServiceAccess, mode: str, root: Path,
                     *, token_field: str | None = None, protocol: ChatProtocol = KIMI) -> dict:
    request = read_request(step, root)
    validate_step(step, request, mode=mode)
    if "message_slice" in step:
        request["messages"] = request.get("messages", [])[:step["message_slice"]]
    request["model"] = service.served_model
    request.pop("max_tokens", None)
    request.pop("max_completion_tokens", None)
    if not step.get("omit_token_parameter"):
        # Omission is a contract probe for the server-side 131072 default. The
        # declared cap still feeds the plan budget.
        # A published fixture may pin the literal wire field even when the
        # environment selects the other alias as the default for this plan.
        request[step.get("token_parameter") or token_field or token_parameter(protocol)] = case["max_output_tokens"]
    check_mode(protocol, service.think_mode)
    protocol.compile(request, step, service.think_mode)
    if not step.get("omit_stream_parameter"):
        request["stream"] = mode == "stream"
    if mode == "stream":
        # An explicit object owns the wire options, including deliberate omission.
        request.setdefault("stream_options", {"include_usage": True})
    if attachment := case.get("source", {}).get("attachment"):
        digest = canonical_hash({k: v for k, v in request.items() if k != "model"})
        if digest != attachment["body_sha256"]:
            raise ConfigError("case_invalid", "compiled request differs from the reviewed attachment", path=[case["id"]])
    return request


def prepare_steps(plan: dict, service: ServiceAccess, root: Path, *, token_field: str | None = None) -> list[PreparedStep]:
    prepared = []
    wire = plan.get("contract_authority", {}).get("stream_protocol")
    if wire is None and not plan["request_budget"]:
        return prepared
    if wire is None:
        raise ConfigError("contract_unknown", "execution requires an explicit wire protocol")
    protocol = resolve_protocol(wire)
    for case in plan["cases"]:
        if case["missing_requirements"]:
            continue
        for repeat, group, index, mode, step in iter_case_steps(case, plan["repeat"]):
            request = materialize_step(step, case, service, mode, root, token_field=token_field, protocol=protocol)
            expect = copy.deepcopy(step["expect"])
            # Each any_of branch that expects a success needs the same derived
            # defaults a single-branch expectation gets.
            for branch in expect.get("any_of") or [expect]:
                if branch["status"] != 200:
                    continue
                if "max_completion_tokens" in branch:
                    branch["completion_accounting"] = plan.get("usage_policy", {}).get("completion_tokens", "generated")
                tools = list(request.get("tools") or [])
                for message in request["messages"]:
                    tools.extend(message.get("tools") or [])
                declared = [tool["function"]["name"] for tool in tools]
                if set(branch.get("tool_names", [])) - set(declared):
                    raise ConfigError("case_invalid", f"{case['id']}: oracle names an undeclared tool")
                branch.setdefault("tool_names", declared)
                if request.get("tool_choice") in ("required", "none"):
                    branch["tools"] = request["tool_choice"]
            prepared.append(PreparedStep(case, repeat, group, index, mode, step, request, expect))
    return prepared
