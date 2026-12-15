"""Frozen plans detect local drift; hashes are integrity checks, not authorization."""
from __future__ import annotations

import fnmatch
import hashlib
import math
import os
from pathlib import Path

from . import __version__
from . import requirements as req
from .case_catalog import build_plan, load_cases, select_cases
from .request_preparation import MAX_RESPONSE_BYTES, PreparedStep, prepare_steps, token_parameter
from .config import ConfigError, ServiceAccess, canonical_hash, redact, safe_path, strict_json, workspace_root
from .contracts import SCHEMA_VERSION, validate_contract
from .model_contract import definition_files, identity, load_profile, contract_groups
from .protocols import ChatProtocol, resolve_protocol

NETWORK_ENV = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "all_proxy", "no_proxy",
               "SSL_CERT_FILE", "SSL_CERT_DIR")


def file_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def producer_identity(root: Path) -> dict[str, str]:
    files = [*sorted((root / "src/novita_self_test").rglob("*.py")),
             *sorted((root / "schemas").glob("*.schema.json")), root / "pyproject.toml", root / "uv.lock"]
    hashes = {path.relative_to(root).as_posix(): file_hash(path) for path in files}
    # Execution detects every change. Comparison can tolerate presentation-only edits.
    presentation = {"src/novita_self_test/cli.py", "src/novita_self_test/reporting.py"}
    evaluation = {name: digest for name, digest in hashes.items() if name not in presentation}
    return {"version": __version__, "source_sha256": canonical_hash(hashes),
            "evaluation_sha256": canonical_hash(evaluation)}


def _inputs(cases: list[dict], model: str, root: Path) -> dict[str, str]:
    paths = set(definition_files(model, root))
    for case in cases:
        paths.add(case["file"])
        for step in case["steps"]:
            if "request_fixture" in step:
                paths.add(step["request_fixture"])
    return {relative: file_hash(safe_path(root, relative)) for relative in sorted(paths)}


def execution_config(*, max_requests: int, timeout: float, protocol: ChatProtocol | None) -> dict:
    if type(max_requests) is not int or max_requests < 0:
        raise ConfigError("request_budget_invalid", "max_requests must be a nonnegative integer")
    if not math.isfinite(timeout) or timeout <= 0:
        raise ConfigError("timeout_invalid", "timeout must be finite and positive")
    return {"token_parameter": token_parameter(protocol), "timeout_seconds": timeout,
            "max_response_bytes": MAX_RESPONSE_BYTES, "max_requests": max_requests,
            "network_env_sha256": canonical_hash({name: os.environ.get(name) for name in NETWORK_ENV})}


def _unit_hashes(prepared: list[PreparedStep]) -> list[dict]:
    return [{"id": unit.case["id"], "repeat": unit.repeat, "group": unit.group, "step": unit.step_index, "mode": unit.mode,
             "request_sha256": canonical_hash(unit.request), "expect_sha256": canonical_hash(unit.expect),
             "binding_sha256": canonical_hash(unit.step.get("continue_from"))} for unit in prepared]


def _measurement_requirements(documents: list[dict], selected: set[str]) -> list[dict]:
    """Pin only field names. One observation can support several requirements."""
    fields = {}
    for doc in documents:
        for item in doc["items"]:
            for rule in item.get("model_checks", []):
                if rule["case"] in selected:
                    key = rule["case"], rule.get("step", 0)
                    fields.setdefault(key, set()).update(rule["expect"])
    return [{"case": case, "step": step, "fields": sorted(names)}
            for (case, step), names in sorted(fields.items())]


def _seal(plan: dict) -> dict:
    plan.pop("plan_sha256", None)
    plan["plan_sha256"] = canonical_hash(plan)
    validate_contract(plan, "plan.schema.json")
    return plan


def _selection(cases: list[dict], documents: list[dict], profile: dict, selectors: list[str] | None,
               filters: list[str] | None, excludes: list[str] | None) -> tuple[list[dict], dict]:
    """Groups are unions. Keep each filter as one set of alternatives."""
    groups = contract_groups(profile)
    intent = {"select": selectors or ["smoke"], "filter": filters or [], "exclude": excludes or []}
    item_ids = [row["id"] for doc in documents for row in doc["items"]]

    def expand(terms):
        expanded = []
        for term in terms:
            if not term.startswith("group:"):
                expanded.append(term)
                continue
            name = term[len("group:"):]
            if name not in groups:
                raise ConfigError("selector_not_found", "no such test group for this contract",
                                  actual=term, expected=sorted(groups), path=["select"])
            expanded.extend(groups[name])
        direct, witnesses = req.resolve_item_selectors(expanded, documents, cases)
        rows = {key for s in expanded if s.startswith("item:") for key in item_ids
                if fnmatch.fnmatchcase(key, s[5:])}
        return [*direct, *sorted(set(witnesses))], rows

    terms, requested = expand(intent["select"])
    excluded, removed = expand(intent["exclude"])
    subsets = []
    for term in intent["filter"]:
        alternatives, rows = expand([term])
        subsets.append({case["id"] for case in select_cases(cases, alternatives)})
        if not requested:
            requested = rows
    selected = select_cases(cases, terms, excludes=excluded, witness_filters=subsets)
    intent["requested_items"] = [key for key in item_ids if key in requested - removed]
    return selected, intent


def check_output_budget(plan: dict, limit: int | None, *, require_hard: bool = False) -> None:
    """A caller may tighten a frozen budget, never silently rely on an estimated server default."""
    if require_hard or plan.get("execution", {}).get("require_hard_output_budget"):
        budget = plan["output_budget"]
        if budget["default_cases"] or budget["default_tokens"]:
            raise ConfigError("output_budget_unbounded", "explicit output limits required for every request",
                              path=["output_budget", "default_cases"], actual=budget["default_cases"])
    if limit is None:
        return
    if type(limit) is not int or limit < 0:
        raise ConfigError("output_budget_invalid", "max output tokens must be a nonnegative integer")
    frozen = plan.get("execution", {}).get("max_output_tokens")
    if frozen is not None and limit > frozen:
        raise ConfigError("plan_override_invalid", "output ceiling cannot exceed the reviewed plan")
    if plan["max_output_tokens_budget"] > limit:
        raise ConfigError("output_budget_exceeded", "planned output exceeds the token ceiling",
                          expected=limit, actual=plan["max_output_tokens_budget"], path=["max_output_tokens_budget"])


def create_plan(*, model: str, selectors: list[str] | None = None,
                filters: list[str] | None = None, excludes: list[str] | None = None, repeat: int = 1,
                service: ServiceAccess | None = None, max_requests: int = 32, timeout: float = 120,
                max_output_tokens: int | None = None, require_hard_output_budget: bool = False,
                root: Path | None = None, retest: dict | None = None) -> dict:
    root = (root or workspace_root()).resolve()
    cases = load_cases(root, model=model)
    documents = req.load_documents(model, root=root)
    selected, selection = _selection(cases, documents, load_profile(model, root), selectors, filters, excludes)
    return _freeze(selected, selection=selection, max_output_tokens=max_output_tokens, model=model,
                   repeat=repeat, service=service, require_hard_output_budget=require_hard_output_budget,
                   max_requests=max_requests, timeout=timeout, root=root, retest=retest)[0]


def _freeze(cases: list[dict], *, model: str, repeat: int, service: ServiceAccess | None,
            max_requests: int, timeout: float, root: Path, retest: dict | None = None,
            selection: dict | None = None, max_output_tokens: int | None = None,
            archived_execution: dict | None = None, require_hard_output_budget: bool = False) -> tuple[dict, list]:
    # Hash before and after resolving fixtures so the plan never approves mixed bytes.
    before = _inputs(cases, model, root)
    producer = producer_identity(root)
    current_cases = {case["id"]: case for case in load_cases(root, model=model)}
    if any(case["id"] not in current_cases or current_cases[case["id"]] != case for case in cases):
        raise ConfigError("plan_drift", "selected case snapshots changed before freezing; create a new plan")
    if service and retest and retest.get("diagnostic"):
        raise ConfigError("plan_invalid", "synthetic retests must remain discovery-only")
    plan = build_plan(cases, model=model, repeat=repeat, root=root)
    check_output_budget(plan, max_output_tokens, require_hard=require_hard_output_budget)
    plan["selection"] = selection or {"select": [c["id"] for c in cases], "filter": [], "exclude": [], "requested_items": []}
    if service is not None and service.model_family != model:
        raise ConfigError("model_mismatch", "service model_family does not match plan")
    wire = plan["contract_authority"]["stream_protocol"]
    protocol = resolve_protocol(wire) if wire else None
    config = archived_execution or execution_config(max_requests=max_requests, timeout=timeout, protocol=protocol)
    if archived_execution is None:
        config["max_output_tokens"] = max_output_tokens
        if require_hard_output_budget:
            config["require_hard_output_budget"] = True
    if service is not None and protocol is not None:
        protocol.validate_target(service.think_mode, plan["contract_authority"], cases)
    if service is not None and plan["request_budget"] > max_requests:
        raise ConfigError("request_budget_exceeded", f"plan needs {plan['request_budget']} requests; ceiling is {max_requests}")
    prepared = prepare_steps(plan, service, root, token_field=config["token_parameter"]) if service is not None else []
    documents = req.load_documents(model, root=root)
    problems = req.validate_documents(documents, list(current_cases.values()), root=root)
    if problems:
        raise ConfigError("requirements_invalid", problems[0]["message"], path=problems[0]["path"])
    contract = identity(model, root, inputs=before)
    if before != _inputs(cases, model, root) or producer != producer_identity(root):
        raise ConfigError("plan_drift", "plan inputs changed during preparation; create a new plan")
    selected_ids = {case["id"] for case in plan["cases"]}
    plan.update(schema_version=SCHEMA_VERSION, kind="endpoint_plan", status="ready", producer=producer, inputs=before, retest=retest,
                contract=contract,
                documents=[{"source": document["document"]["source"], "revision": document["document"]["revision"],
                            "path": document["_path"]} for document in documents],
                items=req.items_for_plan(documents, selected_ids),
                measurement_requirements=_measurement_requirements(documents, selected_ids),
                target=service.public_dict() if service else None,
                executable=service is not None and not any(value.endswith(":unknown") for case in plan["cases"] for value in case["missing_requirements"]),
                execution=config, units=_unit_hashes(prepared),
                opt_in_cases=[case["id"] for case in plan["cases"] if "opt_in" in case["tags"] and not case["missing_requirements"]])
    credential = service.credential() if service and archived_execution is None else ""
    if redact(plan, credential) != plan:
        raise ConfigError("plan_material_forbidden", "plan contains credential-like text; sanitize case or access metadata")
    return _seal(plan), prepared


def load_plan(path: Path) -> dict:
    try:
        plan = strict_json(path.read_text(encoding="utf-8"), reject_duplicates=True)
        validate_contract(plan, "plan.schema.json", read_archive=True)
    except (OSError, ValueError, ConfigError) as exc:
        raise ConfigError("plan_invalid", "cannot read a valid frozen plan") from exc
    return plan


def verify_plan(plan: dict, service: ServiceAccess, *, root: Path | None = None) -> list[PreparedStep]:
    """Execution always checks the current network and token-field settings."""
    return _verify(plan, service, root, archived=False)


def replay_plan(plan: dict, *, root: Path | None = None) -> list[PreparedStep]:
    """Reconstruct prior units offline without reading any endpoint credential."""
    if not plan.get("target"):
        raise ConfigError("plan_target_required", "an archived run needs a bound plan")
    return _verify(plan, ServiceAccess.from_dict(plan["target"]), root, archived=True)


def _verify(plan: dict, service: ServiceAccess, root: Path | None, *, archived: bool) -> list[PreparedStep]:
    root = (root or workspace_root()).resolve()
    try:
        validate_contract(plan, "plan.schema.json", read_archive=True)
        unsigned = {key: value for key, value in plan.items() if key != "plan_sha256"}
        if canonical_hash(unsigned) != plan["plan_sha256"]:
            raise ConfigError("plan_integrity_invalid", "plan hash differs from its content")
        if plan["schema_version"] != SCHEMA_VERSION:
            raise ConfigError("plan_drift", "this archived plan predates the v1 baseline; replan before execution")
        if plan["target"] is None:
            raise ConfigError("plan_target_required", "discovery-only plan cannot execute; plan again with --service-access")
        if not plan["executable"]:
            raise ConfigError("contract_unknown", "selected target requirements are unverified; resolve authoritative evidence before execution")
        if plan["target"] != service.public_dict():
            raise ConfigError("plan_target_mismatch", "public target identity changed; create a new plan")
        if plan["producer"] != producer_identity(root):
            raise ConfigError("plan_drift", "harness implementation or schemas changed; create a new plan")
        for path, digest in plan["inputs"].items():
            if file_hash(safe_path(root, path)) != digest:
                raise ConfigError("plan_drift", "case/profile/fixture inputs changed; create a new plan")
        intent = plan.get("selection")
        if not intent:
            raise ConfigError("plan_drift", "plan lacks frozen selectors, create a new plan")
        selected, selection = _selection(load_cases(root, model=plan["model"]),
                                         req.load_documents(plan["model"], root=root),
                                         load_profile(plan["model"], root), intent["select"],
                                         intent["filter"], intent["exclude"])
        current, prepared = _freeze(selected, model=plan["model"], repeat=plan["repeat"],
                                    selection=selection, max_output_tokens=plan["execution"].get("max_output_tokens"),
                                    service=service, root=root, max_requests=plan["execution"]["max_requests"],
                                    timeout=plan["execution"]["timeout_seconds"], retest=plan["retest"],
                                    require_hard_output_budget=plan["execution"].get("require_hard_output_budget", False),
                                    archived_execution=plan["execution"] if archived else None)
        if current != plan:
            raise ConfigError("plan_drift", "frozen requests, assertions, applicability or execution configuration changed; create a new plan")
        return prepared
    except ConfigError:
        raise
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ConfigError("plan_drift", "cannot verify frozen plan inputs; create a new plan") from exc
