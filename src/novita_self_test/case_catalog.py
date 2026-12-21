"""Discover endpoint cases once, validate their contracts, and build bounded plans."""

from __future__ import annotations

import copy
import difflib
import fnmatch
import json
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError

from .case_semantics import validate_role, validate_step
from .config import (
    ConfigError,
    canonical_hash,
    find_secret,
    safe_path,
    strict_json,
    workspace_root,
)
from .contracts import SCHEMA_VERSION, issue
from .model_contract import DEFAULT_MODEL, load_profile, read_yaml
from .protocols import KIMI, resolve_protocol
from .target_contract import applicability


# Reviewed literals inside the imported Case A history, not credential values.
FIXTURE_PUBLIC_TEXT = frozenset({
    'API_KEY = os.environ.get("MINIMAX_API_KEY")',
    'Password: https://accounts.zoho.eu/home#security/apppasswords',
    'Password: https://myaccount.google.com/apppasswords',
    'password: [REDACTED_SECRET]',
})


def read_request(step: dict[str, Any], root: Path) -> dict[str, Any]:
    if "request_fixture" not in step:
        return copy.deepcopy(step["request"])
    path = safe_path(root, step["request_fixture"])
    try:
        request = strict_json(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ConfigError("case_invalid", f"cannot read request fixture: {path}") from exc
    if not isinstance(request, dict):
        raise ConfigError("case_invalid", f"request fixture must contain an object: {path}")
    allowed = FIXTURE_PUBLIC_TEXT if step["request_fixture"] == "eval/fixtures/conversation_state/case-a-invalid-arguments.jsonl" else frozenset()
    if secret := find_secret(request, allowed_text=allowed):
        raise ConfigError("credential_material_forbidden", f"{path}: {secret}")
    if "request" in request:
        if not isinstance(request["request"], dict):
            raise ConfigError("case_invalid", "fixture.request must be an object")
        return request["request"]
    if "_repeat_run" in request:
        # Imported incident records wrap an API request in source metadata.
        metadata = {"id", "created_at", "prompt_tokens", "completion_tokens", "cached_tokens", "total_tokens", "msg_count", "_repeat_run", "forbidden_arguments"}
        return {key: value for key, value in request.items() if key not in metadata}
    return request


def _validate_expectation(schema: Any, path: list[str | int] | None = None) -> None:
    """Visit schema locations, not data in examples/const/enum; never fetch refs."""
    path = path or []
    if not isinstance(schema, dict):
        return
    for keyword in ("$ref", "$dynamicRef"):
        if keyword in schema and not str(schema[keyword]).startswith("#"):
            raise ConfigError("case_invalid", f"oracle schemas cannot use external {keyword}", path=[*path, keyword])
    for key in ("properties", "patternProperties", "$defs", "definitions", "dependentSchemas"):
        for name, value in schema.get(key, {}).items():
            _validate_expectation(value, [*path, key, name])
    for key in ("items", "contains", "additionalProperties", "unevaluatedProperties", "propertyNames", "not", "if", "then", "else", "unevaluatedItems", "additionalItems"):
        _validate_expectation(schema.get(key), [*path, key])
    for key in ("allOf", "anyOf", "oneOf", "prefixItems"):
        for index, value in enumerate(schema.get(key, [])):
            _validate_expectation(value, [*path, key, index])


def success_branch(expect: dict) -> dict | None:
    """The expectation branch that describes a successful reply, if any.

    An `any_of` step may accept a rejection as one legal outcome, so callers
    that ask "did this step expect success?" must look at every branch instead
    of reading a single status field.
    """
    for branch in expect.get("any_of") or [expect]:
        if branch.get("status") == 200:
            return branch
    return None


def _validate_case(case: dict, path: Path, root: Path, sources: dict, protocol) -> None:
    if protocol is KIMI and not case["id"].startswith(("工程验收", "共享-")):
        raise ConfigError("case_invalid", "Kimi cases use the engineering or shared family", path=["id"])
    if case["source"]["id"] not in sources:
        raise ConfigError("case_invalid", f"unknown source for {case['id']}", path=["source", "id"])
    # The directory is the pipeline stage, and the case's own `stage` must agree
    # with it: that is what makes eval/render/ answer "what runs at rendering"
    # without trusting a field a reader cannot see. `capability` stays a
    # descriptive taxonomy and is no longer tied to a location.
    if case["stage"] != path.parent.name:
        raise ConfigError("case_invalid", "stage must match directory", path=["stage"])
    for index, link in enumerate(case["knowledge"]):
        if not safe_path(root, link).is_file():
            raise ConfigError("case_invalid", f"missing knowledge {link}", path=["knowledge", index])
    validate_role(case)
    for index, step in enumerate(case["steps"]):
        try:
            request = read_request(step, root)
            if protocol:
                protocol.validate_step(step, request)
            if not isinstance(request.get("messages"), list) or not request["messages"]:
                raise ConfigError("case_invalid", "messages must be nonempty", path=["request", "messages"])
            if any(key in request for key in ("model", "stream", "max_tokens", "max_completion_tokens")):
                raise ConfigError("case_invalid", "model/stream/token cap belong to the runner", path=["request"])
            for mode in [step["mode"]] if "mode" in step else case["modes"]:
                validate_step(step, request, mode=mode)
            expect = step["expect"]
            if "continue_from" in step:
                binding = step["continue_from"]
                if binding["step"] >= index or success_branch(case["steps"][binding["step"]]["expect"]) is None:
                    raise ConfigError("case_invalid", "continuation must reference a previous successful step", path=["continue_from", "step"])
                if len({row["name"] for row in binding["tool_results"]}) != len(binding["tool_results"]):
                    raise ConfigError("case_invalid", "canned tool result names must be unique", path=["continue_from", "tool_results"])
            if "same_prompt_as" in expect and expect["same_prompt_as"] >= index:
                raise ConfigError("case_invalid", "same_prompt_as must refer to an earlier step", path=["expect", "same_prompt_as"])
            if "minimum_prompt_delta" in expect and not index:
                raise ConfigError("case_invalid", "prompt delta needs a previous step", path=["expect", "minimum_prompt_delta"])
            for key in ("content_schema", "arguments_schema"):
                if key in expect:
                    try:
                        Draft202012Validator.check_schema(expect[key])
                        _validate_expectation(expect[key], ["expect", key])
                    except SchemaError as exc:
                        raise ConfigError("case_invalid", "invalid oracle schema", path=["expect", key, *exc.path]) from exc
        except ConfigError as exc:
            raise ConfigError(exc.code, str(exc), path=["steps", index, *exc.path]) from exc
    if secret := find_secret(case):
        raise ConfigError("credential_material_forbidden", secret)


def _scan_cases(root: Path, model: str, files: list[str] | None = None, ids: list[str] | None = None) -> tuple[list[dict], list[dict]]:
    try:
        schema = strict_json((root / "schemas/capability-case.schema.json").read_text())
        Draft202012Validator.check_schema(schema)
    except (OSError, ValueError, SchemaError) as exc:
        raise ConfigError("case_invalid", "invalid capability case schema") from exc
    validator = Draft202012Validator(schema)
    profile = load_profile(model, root)
    binding = profile["contract"]
    wire = profile["authority"]["stream_protocol"]
    protocol = resolve_protocol(wire) if wire is not None else None
    sources = read_yaml(safe_path(root, binding["provenance"])).get("sources", {})
    registered = {safe_path(root, f) for f in binding["case_files"]}
    paths = sorted({safe_path(root, f) for f in files} if files else registered)
    cases, diagnostics, seen, found = [], [], set(), set()
    for path in paths:
        if (not path.is_relative_to(root / "eval") or path.name != "cases.jsonl"
                or path.exists() and path not in registered):
            raise ConfigError("path_invalid", "lint files must be registered stage files of this model")
        relative = path.relative_to(root).as_posix()
        try:
            lines = path.read_text(encoding="utf-8").split("\n")
        except (OSError, UnicodeError) as exc:
            diagnostics.append(issue("case_invalid", f"cannot read {relative}: {type(exc).__name__}", path=[relative]))
            continue
        for line_number, line in enumerate(lines, 1):
            if not line.strip():
                continue
            try:
                case = strict_json(line)
                case_id = case.get("id") if isinstance(case, dict) else None
                if ids and case_id not in ids:
                    continue
                if isinstance(case_id, str):
                    found.add(case_id)
                errors = list(validator.iter_errors(case))
                if errors:
                    diagnostics.extend(issue("case_invalid", error.message, path=[relative, line_number, *error.absolute_path]) for error in errors)
                    continue
                if case_id in seen:
                    raise ConfigError("case_invalid", f"duplicate case id: {case_id}", path=["id"])
                seen.add(case_id)
                _validate_case(case, path, root, sources, protocol)
                case.update(file=relative, line=line_number)
                case.setdefault("scope", "endpoint")
                case["request_budget"] = sum(1 for _ in iter_case_steps(case, 1))
                cases.append(case)
            except ConfigError as exc:
                diagnostics.append(issue(exc.code, str(exc), path=[relative, line_number, *exc.path]))
            except ValueError:
                diagnostics.append(issue("case_invalid", "invalid JSON", path=[relative, line_number]))
    for id in sorted(set(ids or []) - found):
        diagnostics.append(issue("selector_not_found", f"case id not found in lint scope: {id}", actual=id))
    if not cases and not diagnostics:
        diagnostics.append(issue("case_invalid", "no endpoint cases found"))
    return cases, diagnostics


def load_cases(root: Path | None = None, *, model: str = DEFAULT_MODEL) -> list[dict[str, Any]]:
    cases, diagnostics = _scan_cases((root or workspace_root()).resolve(), model)
    if diagnostics:
        problem = diagnostics[0]
        raise ConfigError(problem["code"], problem["message"], path=problem["path"])
    return cases


def lint_cases(*, model: str = DEFAULT_MODEL, files: list[str] | None = None, ids: list[str] | None = None, root: Path | None = None) -> dict:
    cases, diagnostics = _scan_cases((root or workspace_root()).resolve(), model, files, ids)
    return {"schema_version": SCHEMA_VERSION, "kind": "case_lint", "model": model, "status": "failed" if diagnostics else "passed",
            "endpoint_requests": 0, "scope": {"files": files or [], "ids": ids or [], "full_catalog": not files and not ids},
            "cases": [{"id": case["id"], "file": case["file"], "line": case["line"]} for case in cases],
            "problems": diagnostics, "warning": "Lint validates only its declared scope, not endpoint behavior or execution permission. Full plans still validate the catalog."}


def matches(case: dict[str, Any], selector: str) -> bool:
    for prefix, key in (("role:", "role"), ("stage:", "stage")):
        if selector.startswith(prefix):
            return selector[len(prefix):] == case[key]
    for prefix, key in (("tag:", "tags"), ("component:", "likely_components")):
        if selector.startswith(prefix):
            return selector[len(prefix):] in case[key]
    if selector == "smoke":
        return "smoke" in case["tags"]
    return (selector == "all" or case["id"] == selector
            or case["capability"] == selector.rstrip("/")
            or case["capability"].startswith(selector.rstrip("/") + "/")
            or fnmatch.fnmatchcase(case["id"], selector)
            or fnmatch.fnmatchcase(case["capability"], selector))


def selector_values(cases: list[dict]) -> list[str]:
    values = {"all", "smoke"}
    for case in cases:
        values.update((case["id"], case["capability"], "role:" + case["role"], "stage:" + case["stage"]))
        values.update("tag:" + tag for tag in case["tags"])
        values.update("component:" + component for component in case["likely_components"])
    return sorted(values)


def select_cases(cases: list[dict[str, Any]], selectors: list[str] | None, *,
                 filters: list[str] | None = None, excludes: list[str] | None = None,
                 witness_filters: list[set[str]] | None = None) -> list[dict[str, Any]]:
    values = selector_values(cases)
    for selector in [*(selectors or ["smoke"]), *(filters or []), *(excludes or [])]:
        if not any(matches(case, selector) for case in cases):
            suggestions = difflib.get_close_matches(selector, values, n=5, cutoff=.5)
            raise ConfigError("selector_not_found", f"selector matched no case: {selector}",
                              actual=selector, expected={"suggestions": suggestions, "valid_values": values}, path=["select"])
    selected = [case for case in cases if any(matches(case, selector) for selector in selectors or ["smoke"])]
    # Preserve user-selected order while refinements only narrow the union.
    selected.sort(key=lambda case: next(i for i, selector in enumerate(selectors or ["smoke"]) if matches(case, selector)))
    selected = [case for case in selected if all(matches(case, selector) for selector in filters or [])
                and all(case["id"] in group for group in witness_filters or [])
                and not any(matches(case, selector) for selector in excludes or [])]
    if not selected:
        raise ConfigError("selection_empty", "selection/refinement matched no cases; no plan generated")
    return selected


def catalog_view(plan: dict) -> dict:
    keys = ("id", "title", "capability", "file", "line", "role", "stage", "determinism", "obligation", "tags", "modes",
            "planned_requests", "max_output_tokens", "required_features", "missing_requirements", "source", "knowledge", "likely_components")
    return {"schema_version": SCHEMA_VERSION, "kind": "case_catalog", "status": "ready", "endpoint_requests": 0,
            "model": plan["model"], "request_budget": plan["request_budget"], "max_output_tokens_budget": plan["max_output_tokens_budget"],
            "cases": [{key: case[key] for key in keys} for case in plan["cases"]],
            "selectors": selector_values(plan["cases"]), "warning": "Discovery view, not an executable frozen plan or authorization."}


def iter_case_steps(case: dict[str, Any], repeat: int):
    """Yield exactly the request units the runner will execute."""
    if case.get("scope", "endpoint") != "endpoint":
        return
    for repeat_index in range(repeat):
        for group, mode in enumerate(case["modes"]):
            for index, step in enumerate(case["steps"]):
                yield repeat_index, group, index, step.get("mode", mode), step


def request_features(request: dict[str, Any]) -> set[str]:
    """Features needed for a successful request, not a negative rejection probe."""
    required: set[str] = set()
    choice = request.get("tool_choice")
    if choice in ("none", "auto", "required"):
        required.add(f"tool_call.choice.{choice}")
    elif isinstance(choice, dict):
        required.add("tool_call.choice.named")
    dynamic_tools = [message["tools"] for message in request.get("messages", []) if isinstance(message, dict) and message.get("tools")]
    if dynamic_tools:
        required.add("tool_call.dynamic_tools")
        if any(tool.get("function", {}).get("parameters") for tools in dynamic_tools for tool in tools if isinstance(tool, dict)):
            required.add("tool_call.schema")
    if request.get("tools"):
        required.add("tool_call")
        if any(tool.get("function", {}).get("parameters") for tool in request["tools"] if isinstance(tool, dict)):
            required.add("tool_call.schema")
    if any(key in request for key in ("reasoning_effort", "thinking")):
        required.add("reasoning")
    if any(isinstance(part, dict) and part.get("type") != "text"
           for message in request.get("messages", []) if isinstance(message, dict) and isinstance(message.get("content"), list)
           for part in message["content"]):
        required.add("multimodal")
    response_format = request.get("response_format")
    if isinstance(response_format, dict) and response_format.get("type") in {"text", "json_object", "json_schema"}:
        required.add(f"structured_output.{response_format['type']}")
    if request.get("reasoning_effort") == "none" or (isinstance(request.get("thinking"), dict) and request["thinking"].get("type") == "disabled"):
        required.add("reasoning.disable")
    return required


def build_plan(cases: list[dict[str, Any]], *, model: str, repeat: int = 1,
               root: Path | None = None) -> dict[str, Any]:
    if type(repeat) is not int or repeat < 1:
        raise ConfigError("plan_invalid", "repeat must be a positive integer")
    root = root or workspace_root()
    profile = load_profile(model, root)
    supported = {name for name, rule in profile["features"].items() if rule["expectation"] in {"required", "optional"}}
    wire = profile["authority"]["stream_protocol"]
    protocol = resolve_protocol(wire) if wire else None
    entries = []
    output_budget = default_tokens = 0
    default_cases = []
    for original in cases:
        case = copy.deepcopy(original)
        if "file" in case and case["file"] not in profile["contract"]["case_files"]:
            raise ConfigError("case_invalid", f"{case['id']} does not belong to {model}", path=["file"])
        required = set(case.get("requires", [])) | {case["capability"].split("/", 1)[0]}
        efforts: set[str] = set()
        candidates_per_round = default_candidates = 0
        for _, _, _, mode, step in iter_case_steps(case, 1):
            request = read_request(step, root)
            validate_step(step, request, mode=mode)
            if protocol:
                protocol.validate_step(step, request)
            if (step.get("omit_token_parameter")
                    and case["max_output_tokens"] != profile["contract"].get("usage_policy", {}).get("default_output_tokens")):
                raise ConfigError("case_invalid", "an omitted output limit requires the declared model default",
                                  path=[case["id"], "max_output_tokens"])
            # n candidates share one HTTP call but can each consume the full
            # cap. Budget the success branch even if a 400 is also legal.
            n = request.get("n", 1)
            count = n if type(n) is int and n > 0 else 1
            candidates_per_round += count
            if step.get("omit_token_parameter"):
                default_candidates += count
            if mode == "stream":
                required.add("streaming")
            # A rejection probe must still run when the malformed feature is not supported.
            if success_branch(step["expect"]) is None:
                continue
            required.update(request_features(request))
            thinking = request.get("thinking")
            effort = thinking.get("effort") if isinstance(thinking, dict) else None
            if step.get("thinking") is False:
                required.add("reasoning.disable")
            if "thinking" in step or "reasoning_effort" in request or isinstance(thinking, dict):
                required.add("reasoning")
            candidates = [step.get("effort"), request.get("reasoning_effort"), effort]
            for value in candidates:
                if value and value != "none":
                    efforts.add(value)
        missing, obligation = applicability(profile, required, efforts)
        if not missing:
            output_budget += candidates_per_round * repeat * case["max_output_tokens"]
            if default_candidates:
                default_cases.append(case["id"])
                default_tokens += default_candidates * repeat * case["max_output_tokens"]
        case["required_features"] = sorted(required)
        case["obligation"] = obligation
        case.update(missing_requirements=sorted(set(missing)),
                    planned_requests=0 if missing else repeat * sum(1 for _ in iter_case_steps(case, 1)))
        entries.append(case)
    plan = {"schema_version": SCHEMA_VERSION, "model": model, "profile_status": profile["status"],
            "profile_notes": profile.get("notes", []), "contract_authority": profile["authority"], "repeat": repeat,
            "enabled_features": sorted(supported), "concurrency": 1, "retries": 0,
            "request_budget": sum(case["planned_requests"] for case in entries),
            "max_output_tokens_budget": output_budget,
            "output_budget": {"explicit_tokens": output_budget - default_tokens, "default_tokens": default_tokens,
                              "default_cases": default_cases},
            "profile_sha256": canonical_hash(profile), "cases": entries}
    if policy := profile["contract"].get("usage_policy"):
        plan["usage_policy"] = policy
    plan["plan_sha256"] = canonical_hash(plan)
    return plan
