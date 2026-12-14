"""Offline component loop: the deterministic boundaries, checked without a server.

Every stage here is a pure function of its input, so a golden and a local adapter
can falsify it in milliseconds instead of a rebuild-and-request cycle. Stages
that need a real checkpoint or the sampler itself are deliberately absent: an
adapter there would only re-test the adapter.
"""

from __future__ import annotations

import difflib
import hashlib
import json
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

from .adapter_process import exchange
from .config import ConfigError, find_secret, redact, safe_path, strict_json, workspace_root
from .contracts import SCHEMA_VERSION, issue
from .model_contract import DEFAULT_MODEL, identity, load_profile

# Code defines the adapter reply shape. The selected profile owns the vectors.
BOUNDARIES: dict[str, dict[str, Any]] = {
    # `render` and `parse` predate this module and keep their own vector format
    # and report schemas. They are listed so the catalog is complete, and the
    # command points at them rather than re-implementing a second format.
    "render": {
        "title": "Prompt rendering / encoding",
        "stage": "render",
        "reply": ("id", "token_ids"),
        "legacy": "renderer",
        "explain": "messages -> token id sequence, checked against a provenance-pinned checkpoint golden",
    },
    "parse": {
        "title": "Tool-call parsing",
        "stage": "tool",
        "reply": ("reasoning", "content", "tool_calls"),
        "legacy": "parser",
        "explain": "generated text chunks -> channels and calls",
    },
    "constrain": {
        "title": "Tool constraint acceptance",
        "stage": "constrain",
        "reply": ("accepted", "reason"),
        "explain": "a tool declaration or response_format -> whether the grammar compiles",
    },
    "normalize": {
        "title": "Message and tool normalization",
        "stage": "normalize",
        "reply": ("messages",),
        "explain": "an OpenAI request -> the ordered normalized message list the renderer will consume",
    },
    "thinking": {
        "title": "K3.1 thinking controls",
        "stage": "normalize",
        "reply": ("channel", "controls"),
        "explain": "a client request -> opening channel and effective effort/keep at the model boundary",
    },
    "assemble": {
        "title": "Stream assembly",
        "stage": "assemble",
        "reply": ("frames",),
        "explain": "parsed channels -> SSE chunk objects, before they are serialized",
    },
    "usage": {
        "title": "Usage serialization",
        "stage": "usage",
        "reply": ("usage",),
        "explain": "counters -> the public usage object including details",
    },
}


def describe(model: str = DEFAULT_MODEL) -> list[dict[str, Any]]:
    root = workspace_root()
    enabled = load_profile(model, root)["contract"]["components"]
    rows = []
    for name, spec in sorted(BOUNDARIES.items()):
        if name not in enabled:
            continue
        vectors = enabled[name]
        command = (f"kimi-harness {spec['legacy']} run" if spec.get("legacy")
                   else f"kimi-harness component run --boundary {name}")
        if model != DEFAULT_MODEL:
            command += f" --model {model}"
        rows.append({"boundary": name, "stage": spec["stage"], "title": spec["title"],
                     "explain": spec["explain"], "bundled_vectors": vectors,
                     "vectors_present": bool(vectors and (root / vectors).is_file()),
                     "command": command})
    return rows


def _vector_path(boundary: str, vectors: Path | None, root: Path, bundled: str | None) -> Path:
    if vectors is not None:
        return vectors
    if bundled is None:
        raise ConfigError("component_vectors_required",
                          f"{boundary} has no repository-owned goldens; supply --vectors explicitly",
                          path=["vectors"])
    return safe_path(root, bundled)


def _load_vectors(path: Path, reply_fields: tuple[str, ...]) -> list[dict]:
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise ConfigError("component_vectors_invalid", f"cannot read vectors: {path}") from exc
    cases = []
    for number, line in enumerate(raw.decode("utf-8").split("\n"), 1):
        if not line.strip():
            continue
        try:
            case = strict_json(line)
        except ValueError as exc:
            raise ConfigError("component_vectors_invalid", f"{path}:{number}: invalid JSON") from exc
        for key in ("id", "request", "expect"):
            if key not in case:
                raise ConfigError("component_vectors_invalid", f"{path}:{number}: missing {key}", path=[key])
        if not isinstance(case["expect"], dict) or not set(reply_fields) <= set(case["expect"]):
            raise ConfigError("component_vectors_invalid",
                              f"{path}:{number}: expect needs {', '.join(reply_fields)}", path=["expect"])
        cases.append(case)
    if not cases:
        raise ConfigError("component_vectors_invalid", f"no vectors in {path}")
    if len({case["id"] for case in cases}) != len(cases):
        raise ConfigError("component_vectors_invalid", "duplicate vector id")
    if secret := find_secret(cases):
        raise ConfigError("credential_material_forbidden", secret)
    return cases


def _value_matches(actual: Any, expected: Any) -> bool:
    """Strict structural equality: bool is not int, and lists keep order."""
    if isinstance(expected, bool) or isinstance(actual, bool):
        return type(actual) is type(expected) and actual == expected
    if isinstance(expected, dict):
        return (isinstance(actual, dict) and actual.keys() == expected.keys()
                and all(_value_matches(actual[key], expected[key]) for key in expected))
    if isinstance(expected, list):
        return isinstance(actual, list) and len(actual) == len(expected) and all(
            _value_matches(a, b) for a, b in zip(actual, expected))
    if isinstance(expected, float) or isinstance(actual, float):
        return isinstance(actual, (int, float)) and not isinstance(actual, bool) and actual == expected
    return actual == expected


def run(boundary: str, vectors: Path | None = None, adapter: str | None = None,
        timeout: float = 30, *, model: str = DEFAULT_MODEL) -> dict:
    root = workspace_root()
    enabled = load_profile(model, root)["contract"]["components"]
    if boundary not in BOUNDARIES or boundary not in enabled:
        raise ConfigError("component_boundary_unknown",
                          f"unknown component boundary: {boundary}",
                          expected=sorted(enabled), path=["boundary"])
    spec = BOUNDARIES[boundary]
    if legacy := spec.get("legacy"):
        raise ConfigError("component_legacy_boundary",
                          f"{boundary} keeps its own vector format; use `kimi-harness {legacy} run`",
                          expected=f"kimi-harness {legacy} validate/run", path=["boundary"])
    report: dict[str, Any] = {"schema_version": SCHEMA_VERSION, "model": model, "contract": identity(model, root),
                              "kind": "component_validation" if adapter is None else "component_report",
                              "status": "passed", "boundary": boundary, "stage": spec["stage"],
                              "vectors": None, "vectors_sha256": None, "vector_count": 0,
                              "results": [], "problems": [], "stderr": "", "endpoint_requests": 0,
                              "warning": "Offline component evidence; it does not replace endpoint behavior."}
    try:
        path = _vector_path(boundary, vectors, root, enabled[boundary])
        before = path.read_bytes()
        cases = _load_vectors(path, spec["reply"])
        if path.read_bytes() != before:
            raise ConfigError("component_vectors_invalid", "vector file changed while loading")
    except (OSError, ConfigError) as exc:
        report.update(status="blocked", problems=[issue("component_vectors_invalid", str(exc))])
        return report
    report.update(vectors=str(path), vectors_sha256=hashlib.sha256(before).hexdigest(), vector_count=len(cases))
    if adapter is None:
        report["results"] = [{"id": case["id"], "status": "validated", "problems": []} for case in cases]
        return report

    echo_id = spec.get("id_echo", True)
    # id is always sent so an adapter can correlate; only `id_echo` boundaries
    # require it back, matching the legacy parser preset.
    requests = [{"id": case["id"], "request": case["request"]} for case in cases]
    lines, report["stderr"], transport_problems, transport_status = exchange(adapter, requests, timeout)
    report["problems"] = transport_problems
    report["status"] = transport_status
    if transport_status != "passed" and not lines:
        return redact(report)
    if len(lines) != len(cases):
        report["problems"].append(issue("adapter_result_count_mismatch", "component result count differs",
                                        expected=len(cases), actual=len(lines)))
    for index, case in enumerate(cases):
        row = {"id": case["id"], "status": "passed", "problems": []}
        try:
            value = strict_json(lines[index])
            if not isinstance(value, dict):
                raise ValueError("result must be an object")
            if echo_id and value.get("id") != case["id"]:
                raise ValueError("result id does not match the input vector")
            for field in spec["reply"]:
                if field not in value:
                    raise ValueError(f"result is missing {field}")
                if not _value_matches(value[field], case["expect"][field]):
                    row["problems"].append(issue("component_value_mismatch", f"{field} differs from the golden",
                                                 expected=case["expect"][field], actual=value[field], path=[field]))
        except (ValueError, IndexError, TypeError) as exc:
            row["problems"].append(issue("adapter_result_invalid", str(exc)))
        row["status"] = "failed" if row["problems"] else "passed"
        report["results"].append(row)
    if report["status"] == "passed" and (report["problems"] or any(row["status"] == "failed" for row in report["results"])):
        report["status"] = "failed"
    return redact(report)


def suggestions(boundary: str) -> list[str]:
    return difflib.get_close_matches(boundary, sorted(BOUNDARIES), n=3, cutoff=.5)
