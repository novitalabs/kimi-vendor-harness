"""Frozen plans detect local drift; hashes are integrity checks, not authorization."""
from __future__ import annotations

import hashlib
import math
import os
from pathlib import Path

from . import __version__
from . import requirements as req
from .case_catalog import build_plan, load_cases, load_profile, select_cases
from .request_preparation import MAX_RESPONSE_BYTES, PreparedStep, prepare_steps, token_parameter
from .config import ConfigError, ServiceAccess, canonical_hash, redact, safe_path, strict_json, workspace_root
from .contracts import validate_contract

NETWORK_ENV = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "all_proxy", "no_proxy",
               "SSL_CERT_FILE", "SSL_CERT_DIR")


def file_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def producer_identity(root: Path) -> dict[str, str]:
    files = [*sorted((root / "src/novita_self_test").glob("*.py")),
             *sorted((root / "schemas").glob("*.schema.json")), root / "pyproject.toml", root / "uv.lock"]
    return {"version": __version__, "source_sha256": canonical_hash({path.relative_to(root).as_posix(): file_hash(path) for path in files})}


DIALECTS = {"kimi": "anthropic", "opensource": "opensource"}


def check_thinking_dialect(model: str, service: ServiceAccess, plan: dict, cases: list[dict], root: Path) -> None:
    """Check both request compilation and the selected counting convention.

    The opensource compiler drops canonical keep. The vendor's opensource
    prompt-token suite also shifts the baseline before applying tolerance.
    Absolute platform counts are only meaningful in the profile's dialect.
    """
    required = load_profile(model, root)["authority"].get("thinking_dialect", "either")
    actual = DIALECTS.get(service.think_mode)
    if required == "either" or actual == required:
        return
    needs = sorted(case["id"] for case in cases
                   if any("thinking_keep" in step or "prompt_tokens" in step["expect"]
                          for step in case["steps"]))
    if not needs:
        return
    raise ConfigError("thinking_dialect_mismatch",
                      f"{model} requires the {required} thinking dialect; the target uses {service.think_mode}",
                      expected={"think_mode": {"anthropic": "kimi", "opensource": "opensource"}[required]},
                      actual={"think_mode": service.think_mode, "affected_cases": needs},
                      path=["service_access", "think_mode"])


def _requirement_paths(model: str, root: Path) -> list[str]:
    try:
        index = req.load_index(model, root=root)
    except ConfigError:
        return []
    base = f"sources/requirements/{model}"
    return [f"{base}/index.yaml", *(f"{base}/{revision}/items.yaml" for revision in index["documents"])]


def _inputs(cases: list[dict], model: str, root: Path) -> dict[str, str]:
    paths = {f"profiles/{model}.yaml", "sources/provenance.yaml", *_requirement_paths(model, root)}
    for case in cases:
        paths.add(case["file"])
        for step in case["steps"]:
            if "request_fixture" in step:
                paths.add(step["request_fixture"])
    return {relative: file_hash(safe_path(root, relative)) for relative in sorted(paths)}


def execution_config(*, max_requests: int, timeout: float) -> dict:
    if type(max_requests) is not int or max_requests < 0:
        raise ConfigError("request_budget_invalid", "max_requests must be a nonnegative integer")
    if not math.isfinite(timeout) or timeout <= 0:
        raise ConfigError("timeout_invalid", "timeout must be finite and positive")
    return {"token_parameter": token_parameter(), "timeout_seconds": timeout,
            "max_response_bytes": MAX_RESPONSE_BYTES, "max_requests": max_requests,
            "network_env_sha256": canonical_hash({name: os.environ.get(name) for name in NETWORK_ENV})}


def _unit_hashes(prepared: list[PreparedStep]) -> list[dict]:
    return [{"id": unit.case["id"], "repeat": unit.repeat, "group": unit.group, "step": unit.step_index, "mode": unit.mode,
             "request_sha256": canonical_hash(unit.request), "expect_sha256": canonical_hash(unit.expect),
             "binding_sha256": canonical_hash(unit.step.get("continue_from"))} for unit in prepared]


def _seal(plan: dict) -> dict:
    plan.pop("plan_sha256", None)
    plan["plan_sha256"] = canonical_hash(plan)
    validate_contract(plan, "plan.schema.json")
    return plan


def create_plan(*, model: str, selectors: list[str] | None = None,
                filters: list[str] | None = None, excludes: list[str] | None = None, repeat: int = 1,
                service: ServiceAccess | None = None, max_requests: int = 32, timeout: float = 120,
                root: Path | None = None, retest: dict | None = None) -> dict:
    root = (root or workspace_root()).resolve()
    load_profile(model, root)
    cases = load_cases(root)
    documents = req.load_documents(model, root=root)
    # `item:` is a requirement-alias, resolved before case selector semantics so
    # union/filter/exclude keep working unchanged.
    selectors, expanded = req.resolve_item_selectors(selectors, documents, cases)
    if expanded:
        selectors = [*selectors, *sorted(set(expanded))]
    # Each item filter matches any of its witnesses. Separate filters still intersect.
    case_filters, witness_filters = [], []
    for selector in filters or []:
        if selector.startswith("item:"):
            _, witnesses = req.resolve_item_selectors([selector], documents, cases)
            witness_filters.append(set(witnesses))
        else:
            case_filters.append(selector)
    excludes, exclude_expanded = req.resolve_item_selectors(excludes, documents, cases)
    if exclude_expanded:
        excludes = [*excludes, *sorted(set(exclude_expanded))]
    selected = select_cases(cases, selectors, filters=case_filters, excludes=excludes, witness_filters=witness_filters)
    return _freeze(selected, model=model, repeat=repeat, service=service,
                   max_requests=max_requests, timeout=timeout, root=root, retest=retest)[0]


def _freeze(cases: list[dict], *, model: str, repeat: int, service: ServiceAccess | None,
            max_requests: int, timeout: float, root: Path, retest: dict | None = None,
            archived_execution: dict | None = None) -> tuple[dict, list]:
    config = archived_execution or execution_config(max_requests=max_requests, timeout=timeout)
    # Hash before and after resolving fixtures so the plan never approves mixed bytes.
    before = _inputs(cases, model, root)
    producer = producer_identity(root)
    current_cases = {case["id"]: case for case in load_cases(root)}
    if any(case["id"] not in current_cases or current_cases[case["id"]] != case for case in cases):
        raise ConfigError("plan_drift", "selected case snapshots changed before freezing; create a new plan")
    plan = build_plan(cases, model=model, repeat=repeat, root=root)
    if service is not None and service.model_family != model:
        raise ConfigError("model_mismatch", "service model_family does not match plan")
    if service is not None:
        check_thinking_dialect(model, service, plan, cases, root)
    if service is not None and plan["request_budget"] > max_requests:
        raise ConfigError("request_budget_exceeded", f"plan needs {plan['request_budget']} requests; ceiling is {max_requests}")
    prepared = prepare_steps(plan, service, root, token_field=config["token_parameter"]) if service is not None else []
    if before != _inputs(cases, model, root) or producer != producer_identity(root):
        raise ConfigError("plan_drift", "plan inputs changed during preparation; create a new plan")
    documents = req.load_documents(model, root=root)
    selected_ids = {case["id"] for case in plan["cases"]}
    plan.update(schema_version=5, kind="endpoint_plan", status="ready", producer=producer, inputs=before, retest=retest,
                documents=[{"source": document["document"]["source"], "revision": document["document"]["revision"],
                            "path": document["_path"]} for document in documents],
                items=req.items_for_plan(documents, selected_ids),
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
        validate_contract(plan, "plan.schema.json")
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
        validate_contract(plan, "plan.schema.json")
        unsigned = {key: value for key, value in plan.items() if key != "plan_sha256"}
        if canonical_hash(unsigned) != plan["plan_sha256"]:
            raise ConfigError("plan_integrity_invalid", "plan hash differs from its content")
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
        available = {case["id"]: case for case in load_cases(root)}
        ids = [case["id"] for case in plan["cases"]]
        if len(set(ids)) != len(ids) or any(id not in available for id in ids):
            raise ConfigError("plan_drift", "selected case ids changed")
        current, prepared = _freeze([available[id] for id in ids], model=plan["model"], repeat=plan["repeat"],
                                    service=service, root=root, max_requests=plan["execution"]["max_requests"],
                                    timeout=plan["execution"]["timeout_seconds"], retest=plan["retest"],
                                    archived_execution=plan["execution"] if archived else None)
        if current != plan:
            raise ConfigError("plan_drift", "frozen requests, assertions, applicability or execution configuration changed; create a new plan")
        return prepared
    except ConfigError:
        raise
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ConfigError("plan_drift", "cannot verify frozen plan inputs; create a new plan") from exc
