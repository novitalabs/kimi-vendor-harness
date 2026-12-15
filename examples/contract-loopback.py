#!/usr/bin/env python3
"""A loopback K3.1-contract fixture: enough to exercise the whole harness chain.

This is not an engine and not evidence about a model. It exists so the harness
itself can be verified end to end — plan, doctor, run, report, item rollup —
before a real deployment is available, and so a regression in the harness is not
mistaken for a regression in a service.

    python examples/contract-loopback.py --port 18080

It answers the shapes the K3.1 contract requires: pinned sampling policy, the
mode-dependent opening token prefix, choice-level internal_content, usage
headers, the empty reasoning boundary frame, and SSE envelopes with a
chatcmpl-<24 hex> id. Faults are switchable for negative controls.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

THINK_OPEN = [163587, 39964, 163589]
RESPONSE_OPEN = [163587, 12092, 163589]
TOKEN_RE = re.compile(r"\w+|[^\w\s]")

# Faults that make the fixture violate the contract on purpose.
FAULTS = {
    "bad_prefix": "send a non-thinking opening prefix in thinking mode",
    "no_keep": "accept thinking.keep but drop prior reasoning",
    "bad_recall": "return an incorrect number with the correct prompt count",
    "extra_prefix": "add four tokens to the single-user prompt baseline",
    "hidden_reasoning": "emit no thinking text but charge reasoning tokens in disabled mode",
    "cached_one": "report cached_tokens=1 on a miss (header and usage agree)",
    "no_usage_header": "omit X-Msh-Usage-Prompt-Tokens",
    "batched_args": "emit tool arguments in one frame",
    "no_boundary": "start content without the empty reasoning boundary frame",
    "content_after_tools": "emit a content frame after a tool call",
    "wrong_temperature_status": "accept a non-default temperature in thinking mode",
}


def object_id(seed: str) -> str:
    return "chatcmpl-" + hashlib.sha1(seed.encode()).hexdigest()[:24]


def content_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(part.get("text") or "" for part in content if isinstance(part, dict) and part.get("type") == "text")
    return ""


def preserve_probe(req: dict[str, Any]) -> bool:
    return any(m.get("content") == "告诉我你上一轮的思考过程" for m in req.get("messages", []))


def prompt_tokens(req: dict[str, Any], faults: set[str]) -> int:
    # These are published fixture values, not a tokenizer implementation.
    if req.get("messages") == [{"role": "user", "content": "Hello, how are you?"}] and req.get("reasoning_effort") == "max":
        return 95 if "extra_prefix" in faults else 91
    if req.get("messages") == [{"role": "system", "content": "你是一个简洁、准确的助手。"},
                               {"role": "user", "content": "你好"}] and "reasoning_effort" in req:
        return 103 if req["reasoning_effort"] == "max" else 104
    if preserve_probe(req) and "no_keep" not in faults:
        return 160
    total = 3
    for message in req.get("messages") or []:
        total += len(TOKEN_RE.findall(content_text(message.get("content"))))
        if thinking_on(req) and "no_keep" not in faults:
            total += len(TOKEN_RE.findall(message.get("reasoning_content") or ""))
        for call in message.get("tool_calls") or []:
            total += len(TOKEN_RE.findall(json.dumps(call.get("function") or {}, ensure_ascii=False)))
    if req.get("tools") or any(message.get("tools") for message in req.get("messages") or []):
        total += 7
    return total


def thinking_on(req: dict[str, Any]) -> bool:
    thinking = req.get("thinking")
    if isinstance(thinking, dict):
        return thinking.get("type") != "disabled"
    return req.get("reasoning_effort") != "none"


def tool_declarations(req: dict[str, Any]) -> list[dict]:
    found = list(req.get("tools") or [])
    for message in req.get("messages") or []:
        found.extend(message.get("tools") or [])
    return found


# Coarse topic hints. A fixture cannot reason; it can read the words a prompt
# uses, which is enough to pick a tool the assertions expect.
TOPICS = {
    "weather": ("weather", "temperature", "天气", "气温", "晴", "雨"),
    "stock": ("stock", "share", "price", "股票", "股价"),
    "time": ("time", "clock", "时间", "几点"),
}


def choose_tool(tools: list[dict], prompt: str, full_prompt: str = "") -> dict | None:
    """Pick the tool the prompt names or clearly implies.

    `full_prompt` carries the prohibitions: a reminder can forbid a tool without
    naming the one to use.
    """
    named = {((tool.get("function") or {}).get("name") or ""): tool for tool in tools}
    names = [name for name in named if name]
    lowered = prompt.lower()
    lower_full = (full_prompt or prompt).lower()
    # A forbidden tool must be excluded before any name match, because the
    # prohibition itself mentions the name.
    forbidden = {name for name in names
                 if re.search(rf"(do not|don.t|不要|禁止|never)[^.。]{{0,60}}{re.escape(name.lower())}", lower_full)
                 or re.search(rf"{re.escape(name.lower())}[^.。]{{0,20}}(not allowed|forbidden)", lower_full)}
    candidates = [tool for tool in tools
                  if ((tool.get("function") or {}).get("name") or "") not in forbidden]
    if not candidates:
        return None
    # Longest name first so `lookup_bay` wins over a prefix like `lookup`.
    for name in sorted((n for n in names if n not in forbidden), key=len, reverse=True):
        if name.lower() in lowered:
            return named[name]
    for topic, words in TOPICS.items():
        if any(word in lowered for word in words):
            for tool in candidates:
                name = (tool.get("function") or {}).get("name") or ""
                if topic in name.lower():
                    return tool
    # A coding/implementation task wants a file-writing tool when one exists.
    if any(word in lowered for word in ("implement", "实现", "写", "create the", "write")):
        for tool in candidates:
            if re.search(r"(write|edit|apply|patch)", ((tool.get("function") or {}).get("name") or "").lower()):
                return tool
    return None


def sample_value(spec: Any, root: Any) -> Any:
    """Produce a value that satisfies the declared schema, resolving local refs."""
    if not isinstance(spec, dict):
        return "x"
    if isinstance(ref := spec.get("$ref"), str) and ref.startswith("#/"):
        node = root
        for part in ref[2:].split("/"):
            node = node.get(part) if isinstance(node, dict) else None
        return sample_value(node, root)
    kind = spec.get("type")
    if kind == "object" or "properties" in spec:
        value = {name: sample_value(child, root) for name, child in (spec.get("properties") or {}).items()}
        for name in spec.get("required") or []:
            value.setdefault(name, "x")
        return value
    if kind == "array":
        item = sample_value(spec.get("items") or {}, root)
        return [] if "minItems" not in spec else [item]
    if kind == "integer":
        return 1
    if kind == "number":
        return 1.5
    if kind == "boolean":
        return True
    if kind == "null":
        return None
    if "enum" in spec and spec["enum"]:
        return spec["enum"][0]
    if "const" in spec:
        return spec["const"]
    if kind == "string":
        # Padding gives the incremental-argument check real payload to measure;
        # the check counts characters inside JSON strings, so pad generously.
        minimum = spec.get("minLength") or 0
        return "x" * max(minimum, 400)
    return "x"


def sample_arguments(tool: dict) -> str:
    function = tool.get("function") or {}
    params = function.get("parameters") or {}
    value = sample_value(params, params) if params else {}
    return json.dumps(value, ensure_ascii=False)


def usage_for(req: dict[str, Any], completion: int, faults: set[str], reasoning: int = 0) -> dict:
    prompt = prompt_tokens(req, faults)
    cached = 1 if "cached_one" in faults else 0
    return {"prompt_tokens": prompt, "completion_tokens": completion,
            "total_tokens": prompt + completion,
            "prompt_tokens_details": {"cached_tokens": cached},
            "completion_tokens_details": {"reasoning_tokens": reasoning}}


VALID_TYPES = {"string", "number", "integer", "boolean", "object", "array", "null"}


def schema_error(schema: Any, path: str = "schema") -> str | None:
    """Minimal structural validation: the fixture must reject what a real one would."""
    if not isinstance(schema, dict):
        return f"{path} must be an object"
    declared = schema.get("type")
    if declared is not None:
        kinds = declared if isinstance(declared, list) else [declared]
        if any(kind not in VALID_TYPES for kind in kinds):
            return f"{path}.type is not a JSON type"
    required = schema.get("required")
    if required is not None and not isinstance(required, list):
        return f"{path}.required must be an array"
    for name, value in (schema.get("properties") or {}).items():
        if error := schema_error(value, f"{path}.properties.{name}"):
            return error
    if (ref := schema.get("$ref")) is not None:
        if not isinstance(ref, str) or not ref.startswith("#/"):
            return f"{path}.$ref must point inside the document"
    if "strict" in schema and not isinstance(schema["strict"], bool):
        return f"{path}.strict must be a boolean"
    return None


def resolve_local_ref(document: Any, ref: str) -> bool:
    node = document
    for part in ref[2:].split("/"):
        if not isinstance(node, dict) or part not in node:
            return False
        node = node[part]
    return True


def refs_resolve(document: Any, node: Any) -> str | None:
    if isinstance(node, dict):
        ref = node.get("$ref")
        if isinstance(ref, str) and ref.startswith("#/") and not resolve_local_ref(document, ref):
            return f"unresolvable $ref: {ref}"
        for value in node.values():
            if error := refs_resolve(document, value):
                return error
    elif isinstance(node, list):
        for value in node:
            if error := refs_resolve(document, value):
                return error
    return None


TOOL_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]{0,127}$")


def declaration_error(req: dict[str, Any]) -> str | None:
    for message in req.get("messages") or []:
        if not isinstance(message, dict):
            return "a message must be an object"
        if "tools" in message:
            if message.get("role") != "system":
                return "message-level tools belong on a system message"
            if not isinstance(message["tools"], list):
                return "message-level tools must be an array"
            # A declaration message carries tools *instead of* body text; both
            # at once is ambiguous about what enters the tokenized context.
            if content_text(message.get("content")):
                return "a system message cannot carry both content and tools"
    seen_names: set[str] = set()
    for tool in tool_declarations(req):
        if not isinstance(tool, dict):
            return "a tool declaration must be an object"
        if tool.get("type") != "function":
            return "a tool declaration must use type=function"
        function = tool.get("function")
        if not isinstance(function, dict) or not function.get("name"):
            return "a tool declaration needs function.name"
        name = function["name"]
        if not isinstance(name, str) or not TOOL_NAME_RE.match(name):
            return f"tool name is invalid: {name!r}"
        if "strict" in function and not isinstance(function["strict"], bool):
            return "function.strict must be a boolean"
        if "strict" in tool and not isinstance(tool["strict"], bool):
            return "tool.strict must be a boolean"
        if name in seen_names:
            return f"duplicate tool name: {name}"
        seen_names.add(name)
        parameters = function.get("parameters") or {}
        if error := schema_error(parameters):
            return error
        if error := refs_resolve(parameters, parameters):
            return error
    for message in req.get("messages") or []:
        if isinstance(message, dict) and message.get("role") == "tool" and not message.get("tool_call_id"):
            return "a tool message needs tool_call_id"
    # A required tool choice needs at least one usable declaration.
    if req.get("tool_choice") == "required" and not tool_declarations(req):
        return "tool_choice=required needs a declared tool"
    if req.get("tool_choice") not in (None, "auto", "none", "required"):
        return "tool_choice value is unsupported"
    response_format = req.get("response_format")
    if isinstance(response_format, dict) and response_format.get("type") == "json_schema":
        body = response_format.get("json_schema")
        if not isinstance(body, dict):
            return "response_format.json_schema must be an object"
        if not body.get("name"):
            return "response_format.json_schema needs a name"
        if schema := body.get("schema"):
            if error := schema_error(schema):
                return error
            if error := refs_resolve(schema, schema):
                return error
    if isinstance(response_format, dict) and response_format.get("type") not in {None, "text", "json_object", "json_schema"}:
        return "response_format.type is unsupported"
    if isinstance(response_format, dict) and response_format.get("type") == "json_schema":
        body = response_format.get("json_schema")
        if not isinstance(body, dict):
            return "response_format json_schema must be an object"
        if not body.get("name"):
            return "response_format json_schema needs a name"
        if not isinstance(body.get("schema"), dict):
            return "response_format json_schema needs a schema object"
        if "strict" in body and not isinstance(body["strict"], bool):
            return "response_format json_schema strict must be a boolean"
    return None


def reject(req: dict[str, Any], faults: set[str]) -> dict | None:
    """Return an error body when the request violates the pinned policy."""
    if error := declaration_error(req):
        return {"error": {"message": error, "type": "invalid_request_error", "code": "invalid_schema"}}
    enabled = thinking_on(req)
    temperature = req.get("temperature")
    if enabled and temperature is not None and temperature != 1.0:
        if "wrong_temperature_status" in faults:
            return None
        return {"error": {"message": "temperature is fixed at 1.0 while thinking is enabled",
                          "type": "invalid_request_error", "code": "invalid_temperature", "param": "temperature"}}
    effort = (req.get("thinking") or {}).get("effort") if isinstance(req.get("thinking"), dict) else None
    if effort is not None and effort not in {"low", "high", "max"}:
        return {"error": {"message": "thinking.effort must be low, high or max",
                          "type": "invalid_request_error", "code": "invalid_effort", "param": "thinking.effort"}}
    if req.get("n") not in (None, 1):
        return {"error": {"message": "n is fixed at 1", "type": "invalid_request_error",
                          "code": "unsupported_n", "param": "n"}}
    return None


def body_chunks(req: dict[str, Any], faults: set[str]) -> tuple[list[dict], dict]:
    """Build a contract-shaped stream for this request."""
    enabled = thinking_on(req)
    internal = bool((req.get("stream_options") or {}).get("include_internal_content"))
    tools = tool_declarations(req)
    choice = req.get("tool_choice")
    users = [content_text(message.get("content")) for message in req.get("messages") or []
             if isinstance(message, dict) and message.get("role") == "user"]
    last_user = users[-1] if users else ""
    all_user_text = " ".join(users)
    chunks: list[dict] = []
    prefix = RESPONSE_OPEN if ("bad_prefix" in faults and enabled) else (THINK_OPEN if enabled else RESPONSE_OPEN)
    slots: list[int] = []

    wants_logprobs = req.get("logprobs") is True
    top_count = req.get("top_logprobs")

    def logprob_payload(text: str) -> dict:
        entries = []
        for token in (TOKEN_RE.findall(text) or [text]):
            entry = {"token": token, "logprob": -0.5, "bytes": list(token.encode("utf-8"))}
            if top_count is not None:
                candidates = []
                for index in range(top_count):
                    candidate = chr(97 + index % 26)
                    candidates.append({"token": candidate, "logprob": None,
                                       "bytes": list(candidate.encode("utf-8"))})
                entry["top_logprobs"] = candidates
            entries.append(entry)
        return {"content": entries}

    def frame(delta: dict, finish: str | None = None, **extra) -> dict:
        choice = {"index": 0, "delta": delta, "finish_reason": finish, **extra}
        if wants_logprobs and (delta.get("content") or finish is not None):
            choice["logprobs"] = logprob_payload(delta.get("content") or "")
        return {"choices": [choice]}

    def close_internal(delta_present: bool) -> None:
        """Attach token metadata to every substantive delta, as the contract asks."""
        if not internal or not delta_present:
            return
        entries = []
        needed = 3 - len(slots)
        if needed > 0:
            take = prefix[len(slots):len(slots) + needed]
            slots.extend(take)
            entries.extend({"token_ids": [token], "logprobs": [-9999.0]} for token in take)
        elif slots:
            # Later positions carry real (non-positive) selected scores.
            entries.append({"token_ids": [700 + len(slots)], "logprobs": [-0.25]})
            slots.append(700 + len(slots))
        if entries:
            chunks[-1]["choices"][0]["internal_content"] = entries

    chunks.append(frame({"role": "assistant", "content": ""}))
    close_internal(True)

    if enabled:
        chunks.append(frame({"reasoning_content": "Considering the request."}))
        close_internal(True)
        if "no_boundary" not in faults:
            chunks.append(frame({"reasoning_content": ""}))
            close_internal(True)

    history_ids = [call.get("id") for message in req.get("messages") or []
                   for call in message.get("tool_calls") or [] if call.get("id")]
    # Without an explicit choice, a conversation that has been calling tools keeps
    # calling; that is the shape the long-history recovery cases exercise.
    wants_tool = bool(tools) and (choice in ("required", "auto")
                                  or (choice is None and bool(history_ids)))
    if wants_tool:
        # A trailing harness reminder names tools it does not want chosen, so the
        # task text is everything except that reminder.
        task_text = " ".join(text for text in users if not text.lstrip().startswith("<system-reminder"))
        tool = (choose_tool(tools, task_text or last_user, all_user_text)
                or choose_tool(tools, all_user_text, all_user_text) or tools[0])
        name = (tool.get("function") or {}).get("name") or "tool"
        # <name>_<global_index>: the next index is max(existing suffix) + 1.
        suffixes = []
        for existing in history_ids:
            prefix, _, suffix = str(existing).rpartition("_")
            if suffix.isdecimal():
                suffixes.append(int(suffix))
        next_index = (max(suffixes) + 1) if suffixes else 0
        call_id = f"{name}_{next_index}"
        # "once for X and once for Y" asks for two calls in one response.
        wants_two = bool(re.search(r"\bonce\b.{0,60}\bonce\b|twice|two calls", last_user.lower()))
        arguments = sample_arguments(tool)
        chunks.append(frame({"tool_calls": [{"index": 0, "id": call_id, "type": "function",
                                             "function": {"name": name, "arguments": ""}}]}))
        close_internal(True)
        if "batched_args" in faults:
            chunks.append(frame({"tool_calls": [{"index": 0, "function": {"arguments": arguments}}]}))
            close_internal(True)
        else:
            # Each index streams its own complete arguments, and one index's
            # blocks finish before the next index starts (clustering).
            payloads = [arguments]
            if wants_two:
                second = json.loads(arguments)
                routes = re.findall(r"\b[A-Z]\d{1,3}\b", last_user)
                for key, value in second.items():
                    if isinstance(value, str):
                        second[key] = routes[1] if len(routes) > 1 else value + "-2"
                payloads.append(json.dumps(second, ensure_ascii=False))
            for index, payload in enumerate(payloads):
                # The header frame already announced index 0; a second call needs
                # its own header before its arguments, and indices stay clustered.
                if index > 0:
                    chunks.append(frame({"tool_calls": [{
                        "index": index, "id": f"{name}_{next_index + index}", "type": "function",
                        "function": {"name": name, "arguments": ""}}]}))
                    close_internal(True)
                half = max(1, len(payload) // 2)
                for part in (payload[:half], payload[half:]):
                    chunks.append(frame({"tool_calls": [{"index": index, "function": {"arguments": part}}]}))
                    close_internal(True)
        finish = "tool_calls"
    else:
        reply = reply_text(req, last_user)
        if preserve_probe(req):
            reply = "473, 921, 235" if faults & {"bad_recall", "no_keep"} else "473, 921, 235, 215, 222"
        cap = output_cap(req)
        finish = "stop"
        if cap is not None and cap <= 1:
            # Prompt-only probes budget a single token and permit truncation.
            finish = "length"
        else:
            step = max(1, len(reply) // 3)
            for index in range(0, len(reply), step):
                chunks.append(frame({"content": reply[index:index + step]}))
                close_internal(True)
            if "content_after_tools" in faults:
                chunks.append(frame({"content": ""}))
                close_internal(True)

    reasoning = 5 if enabled or "hidden_reasoning" in faults else 0
    completion = sum(len(TOKEN_RE.findall(json.dumps(chunk))) for chunk in chunks) // 3
    if (cap := output_cap(req)) is not None:
        # Report what was actually produced, never more than the cap allows.
        completion = min(completion, cap)
    usage = usage_for(req, completion, faults, min(reasoning, completion))
    # P0.4: the finish frame carries per-candidate usage regardless of include_usage.
    chunks.append(frame({}, finish, usage=usage))
    return chunks, usage


def tool_result_value(req: dict[str, Any], name: str) -> Any:
    """Reuse a value the conversation already produced, as a model would."""
    for message in req.get("messages") or []:
        if isinstance(message, dict) and message.get("role") == "tool":
            try:
                payload = json.loads(content_text(message.get("content")) or "{}")
            except ValueError:
                continue
            if isinstance(payload, dict) and name in payload:
                return payload[name]
    return None


def output_cap(req: dict[str, Any]) -> int | None:
    for key in ("max_completion_tokens", "max_tokens"):
        if isinstance(req.get(key), int):
            return req[key]
    return None


def reply_text(req: dict[str, Any], last_user: str) -> str:
    """Honour response_format: the public turn must match what was asked for."""
    response_format = req.get("response_format")
    kind = response_format.get("type") if isinstance(response_format, dict) else None
    if kind == "json_object":
        return json.dumps({"summary": last_user or "ok"}, ensure_ascii=False)
    if kind == "json_schema":
        body = response_format.get("json_schema")
        if isinstance(body, str):
            return "{}"
        # A malformed declaration is rejected in `reject`; never crash on it here.
        schema = (body.get("schema") if isinstance(body, dict) else None) or {}
        if not isinstance(schema, dict):
            return "{}"
        properties = schema.get("properties") or {}
        value = {}
        for name, spec in properties.items():
            spec = spec if isinstance(spec, dict) else {}
            if spec.get("type") == "object":
                value[name] = {}
            elif spec.get("type") == "array":
                value[name] = []
            elif spec.get("type") == "integer":
                value[name] = 1
            elif spec.get("type") == "number":
                value[name] = 1.5
            elif spec.get("type") == "boolean":
                value[name] = True
            elif "enum" in spec and spec["enum"]:
                value[name] = spec["enum"][0]
            elif "const" in spec:
                value[name] = spec["const"]
            else:
                value[name] = tool_result_value(req, name) or "x"
        for name in schema.get("required") or []:
            value.setdefault(name, "x")
        return json.dumps(value, ensure_ascii=False)
    words = last_user.split()[:12] or ["OK"]
    return "The answer is " + " ".join(words[:8]) + "."


class Handler(BaseHTTPRequestHandler):
    faults: set[str] = set()
    server_version = "K31ContractLoopback"

    def log_message(self, *args: Any) -> None:
        pass

    def _send(self, status: int, body: bytes, content_type: str, headers: dict[str, str]) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Msh-ProviderDeployId", "loopback-fixture")
        for name, value in headers.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)
        self.wfile.flush()

    def do_GET(self) -> None:
        body = json.dumps({"object": "list", "data": [{"id": "kimi-k31-pro", "object": "model"}]}).encode()
        self._send(200, body, "application/json", {})

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        try:
            req = json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            self._send(400, b'{"error":{"message":"invalid JSON","type":"invalid_request_error"}}',
                       "application/json", {})
            return
        error = reject(req, self.faults)
        if error is not None:
            self._send(400, json.dumps(error).encode(), "application/json", {})
            return
        stream = bool(req.get("stream"))
        chunks, usage = body_chunks(req, self.faults)
        headers = {}
        if "no_usage_header" not in self.faults:
            headers["X-Msh-Usage-Prompt-Tokens"] = str(usage["prompt_tokens"])
            headers["X-Msh-Usage-Cached-Tokens"] = str(usage["prompt_tokens_details"]["cached_tokens"])

        if not stream:
            choice = chunks[-1]["choices"][0]
            message: dict[str, Any] = {"role": "assistant", "content": ""}
            content = "".join(chunk["choices"][0]["delta"].get("content") or "" for chunk in chunks)
            reasoning = "".join(chunk["choices"][0]["delta"].get("reasoning_content") or "" for chunk in chunks)
            message["content"] = content
            if reasoning:
                message["reasoning_content"] = reasoning
            calls = [chunk["choices"][0]["delta"]["tool_calls"][0] for chunk in chunks
                     if chunk["choices"][0]["delta"].get("tool_calls")]
            if calls:
                merged: dict[int, dict] = {}
                for call in calls:
                    slot = merged.setdefault(call["index"], {"id": call.get("id"), "type": "function",
                                                             "function": {"name": None, "arguments": ""}})
                    if call.get("id"):
                        slot["id"] = call["id"]
                    function = call.get("function") or {}
                    if function.get("name"):
                        slot["function"]["name"] = function["name"]
                    slot["function"]["arguments"] += function.get("arguments") or ""
                message["tool_calls"] = [merged[key] for key in sorted(merged)]
            body = {"id": object_id(json.dumps(req, sort_keys=True)), "object": "chat.completion",
                    "created": 1700000000, "model": req.get("model"),
                    "choices": [{"index": 0, "message": message, "finish_reason": choice["finish_reason"],
                                 "usage": usage}],
                    "usage": usage}
            self._send(200, json.dumps(body).encode(), "application/json", headers)
            return

        identity = object_id(json.dumps(req, sort_keys=True))
        lines = []
        for index, chunk in enumerate(chunks):
            payload = {"id": identity, "object": "chat.completion.chunk", "created": 1700000000,
                       "model": req.get("model"), **chunk}
            lines.append(f"data: {json.dumps(payload, ensure_ascii=False)}\n\n")
        if req.get("stream_options", {}).get("include_usage"):
            summary = {"id": identity, "object": "chat.completion.chunk", "created": 1700000000,
                       "model": req.get("model"), "choices": [], "usage": usage}
            lines.append(f"data: {json.dumps(summary, ensure_ascii=False)}\n\n")
        lines.append("data: [DONE]\n\n")
        self._send(200, "".join(lines).encode(), "text/event-stream", headers)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=18080)
    parser.add_argument("--faults", default="", help="comma separated: " + ", ".join(sorted(FAULTS)))
    args = parser.parse_args()
    Handler.faults = {value for value in args.faults.split(",") if value}
    unknown = Handler.faults - set(FAULTS)
    if unknown:
        raise SystemExit(f"unknown faults: {sorted(unknown)}")
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    print(f"contract loopback on http://127.0.0.1:{args.port}/v1 faults={sorted(Handler.faults)}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
