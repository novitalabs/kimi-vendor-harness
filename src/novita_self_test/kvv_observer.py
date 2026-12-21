"""Isolated pytest observation. Keep only status counters and the Params control labels."""
from __future__ import annotations

import json
import os
import platform
from collections import Counter
from importlib.metadata import version
from pathlib import Path

import httpx


def _label(request: httpx.Request) -> str:
    """Request-only whitelist. Never retain messages, tool names, URLs or response bodies."""
    try:
        data = json.loads(request.content)
        if "tools" in data:
            return "tool_name_length=" + str(len(data["tools"][0]["function"]["name"]))
        thinking = data["thinking"]
        if thinking == {"type": "enabled", "keep": "all", "effort": "max"}:
            prefix = "enabled."
        elif thinking == {"type": "disabled"}:
            prefix = "disabled."
        else:
            return "other"
        fields = {key: data[key] for key in data if key not in {"messages", "model", "thinking"}}
        if not fields:
            return prefix + "default"
        if len(fields) == 1:
            key, value = next(iter(fields.items()))
            if key in {"temperature", "top_p", "presence_penalty", "frequency_penalty", "n"} and type(value) in (float, int):
                if type(value) is float and value.is_integer():
                    value = int(value)
                return prefix + key + "=" + str(value)
    except (ValueError, KeyError, TypeError, IndexError, httpx.RequestNotRead):
        pass
    return "other"


def pytest_configure(config):
    if config.option.collectonly:
        return
    original = httpx.Client.send
    counts = Counter()
    parameters = []

    def observe(client, request, *args, **kwargs):
        try:
            result = original(client, request, *args, **kwargs)
        except httpx.RequestError:
            counts["transport"] += 1
            raise
        counts[str(result.status_code)] += 1
        if os.environ.get("KVH_PARAMS") == "1":
            parameters.append([_label(request), result.status_code])
        return result

    def finish():
        httpx.Client.send = original
        versions = {p: version(p) for p in ("openai", "httpx", "pytest", "pytest-xdist", "pytest-rerunfailures")}
        versions["python"] = platform.python_version()
        path = Path(os.environ["KVH_HTTP_DIR"]) / f"worker-{os.getpid()}.json"
        path.write_text(json.dumps({"counts": counts, "versions": versions, "parameters": parameters}), encoding="utf-8")

    httpx.Client.send = observe
    config.add_cleanup(finish)
