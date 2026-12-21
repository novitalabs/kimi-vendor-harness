"""Reviewed wire implementations. Contract data may select, never import, code."""
from __future__ import annotations

from dataclasses import dataclass

from .config import ConfigError


@dataclass(frozen=True)
class ChatProtocol:
    name: str
    modes: tuple[str, ...]
    endpoint: str = "/chat/completions"
    token_field_env: str | None = None
    markers: tuple[str, ...] = ()
    reasoning_field: str | None = None
    abnormal_endings: frozenset[str] = frozenset()
    response_headers: frozenset[str] = frozenset()

    def validate_target(self, mode: str, authority: dict, cases: list[dict]) -> None:
        check_mode(self, mode)

    def validate_profile(self, profile: dict) -> None:
        binding = profile["contract"]
        if (profile["authority"]["thinking_dialect"] != "none" or profile["efforts"]
                or binding["suites"] or {"thinking", "parse"} & binding["components"].keys()
                or binding.get("thinking_items")
                or binding.get("usage_policy", {}).get("completion_tokens") == "pending_channel_prefix"):
            raise ConfigError("profile_invalid", f"{self.name} has no Kimi-specific extensions")

    def validate_step(self, step: dict, request: dict) -> None:
        """The base protocol supports explicit text, tool, JSON and ordinary usage checks."""
        controls = {"thinking", "thinking_effort", "reasoning_effort", "enable_thinking", "chat_template_kwargs"}
        options = request.get("stream_options")
        if ("thinking" in step or controls.intersection(request)
                or isinstance(options, dict) and options.get("include_internal_content")):
            raise ConfigError("case_invalid", f"unsupported thinking controls for {self.name}", path=["request"])
        expect = step["expect"]
        for branch in expect.get("any_of") or [expect]:
            reserved = {"reasoning", "no_marker_leak", "usage_details", "stream_checks"}
            if reserved.intersection(branch):
                raise ConfigError("case_invalid", f"unsupported protocol assertion for {self.name}", path=["expect"])

    def compile(self, request: dict, step: dict, mode: str) -> None:
        self.validate_step(step, request)


class KimiChatProtocol(ChatProtocol):
    def validate_target(self, mode: str, authority: dict, cases: list[dict]) -> None:
        super().validate_target(mode, authority, cases)
        # The alternative dialect drops keep and shifts absolute token baselines.
        required = authority["thinking_dialect"]
        if required == "either":
            return
        expected = {"anthropic": "kimi", "opensource": "opensource"}[required]
        if mode == expected:
            return
        needs = sorted(c["id"] for c in cases
                       if any("thinking_keep" in s or "prompt_tokens" in s["expect"] for s in c["steps"]))
        if needs:
            raise ConfigError("thinking_dialect_mismatch", f"these cases require the {required} dialect",
                              expected={"think_mode": expected}, actual={"think_mode": mode, "affected_cases": needs},
                              path=["service_access", "think_mode"])

    def validate_profile(self, profile: dict) -> None:
        if profile["contract"]["vendor"] != "moonshot" or profile["authority"]["thinking_dialect"] == "none":
            raise ConfigError("profile_invalid", "this Kimi protocol requires a Moonshot contract and thinking dialect")

    def validate_step(self, step: dict, request: dict) -> None:
        # The Kimi extension accepts both canonical controls and literal
        # malformed-input probes. Generic authoring invariants apply separately.
        return None

    def compile(self, request: dict, step: dict, mode: str) -> None:
        if "thinking" not in step:
            return
        enabled = step["thinking"]
        if mode == "opensource":
            request["reasoning_effort"] = step["effort"] if enabled else "none"
        elif enabled:
            request["thinking"] = {"type": "enabled", "effort": step["effort"]}
            keep = step.get("thinking_keep")
            if keep != "omit":
                request["thinking"]["keep"] = keep or "all"
        else:
            request["thinking"] = {"type": "disabled"}


KIMI = KimiChatProtocol("kimi-stream-k31", ("kimi", "opensource"), token_field_env="KVV_TOKEN_PARAM",
                        markers=("<|open|>", "<|close|>", "<|sep|>", "<|end_of_msg|>"),
                        reasoning_field="reasoning_content",
                        abnormal_endings=frozenset({"unexpected_state", "malformed_byte_sequence", "engine_overloaded",
                                                    "server_interrupted", "repeat", "unknown"}),
                        response_headers=frozenset({"msh-request-id", "x-msh-trace-id", "x-moongate-request-id",
                                                    "x-msh-providerdeployid", "x-msh-usage-prompt-tokens",
                                                    "x-msh-usage-cached-tokens"}))
OPENAI_CHAT = ChatProtocol("openai-chat-v1", ("none",))
PROTOCOLS = {p.name: p for p in (KIMI, OPENAI_CHAT)}


def resolve_protocol(name: str) -> ChatProtocol:
    if name not in PROTOCOLS:
        raise ConfigError("profile_invalid", "no registered wire implementation", actual=name)
    return PROTOCOLS[name]


def check_mode(protocol: ChatProtocol, mode: str) -> None:
    if mode not in protocol.modes:
        raise ConfigError("thinking_dialect_mismatch", f"{protocol.name} cannot compile think_mode={mode}",
                          expected=list(protocol.modes), actual=mode, path=["service_access", "think_mode"])
