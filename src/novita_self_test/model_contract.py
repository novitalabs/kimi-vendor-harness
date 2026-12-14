"""One reviewed model release selects its own resources and a built-in wire protocol."""
from __future__ import annotations

import copy
import hashlib
import re
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

import yaml
from jsonschema import Draft202012Validator

from .config import ConfigError, canonical_hash, find_secret, safe_path, strict_json, workspace_root
from .contracts import SCHEMA_VERSION
from .protocols import resolve_protocol

DEFAULT_MODEL = "kimi-k31-pro"


_yaml_cache: ContextVar[dict | None] = ContextVar("contract_yaml", default=None)


@contextmanager
def contract_reads():
    """Reuse decoded YAML only within one command. Every read still checks current file bytes."""
    token = _yaml_cache.set({})
    try:
        yield
    finally:
        _yaml_cache.reset(token)


def read_yaml(path: Path) -> dict:
    try:
        text = path.read_text(encoding="utf-8")
        cache = _yaml_cache.get()
        if cache is None:
            value = yaml.safe_load(text)
        else:
            if text not in cache:
                cache[text] = yaml.safe_load(text)
            value = copy.deepcopy(cache[text])
    except (OSError, yaml.YAMLError) as exc:
        raise ConfigError("configuration_invalid", f"cannot read {path}") from exc
    if not isinstance(value, dict):
        raise ConfigError("configuration_invalid", f"expected a mapping: {path}")
    return value


def check_key(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[a-z0-9][a-z0-9._-]*", value):
        raise ConfigError("profile_invalid", "invalid model profile name")
    return value


def load_profile(model: str, root: Path | None = None) -> dict:
    root = (root or workspace_root()).resolve()
    profile = read_yaml(safe_path(root, f"profiles/{check_key(model)}.yaml"))
    try:
        schema = strict_json((root / "schemas/capability-profile.schema.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ConfigError("profile_invalid", "cannot read capability profile schema") from exc
    error = next(Draft202012Validator(schema).iter_errors(profile), None)
    if error or profile.get("model_id") != model:
        detail = error.message if error else "model_id mismatch"
        raise ConfigError("profile_invalid", f"{model}: {detail}")
    if find_secret(profile):
        raise ConfigError("credential_material_forbidden", "credential-like material in model profile")
    binding = profile["contract"]
    vector_files = [v for v in binding["components"].values() if v is not None]
    for path in [binding["provenance"], *binding["case_files"], *vector_files]:
        if safe_path(root, path) != root / path:
            raise ConfigError("profile_invalid", f"model resources cannot be redirected: {path}")
    protocol = profile["authority"]["stream_protocol"]
    if protocol is not None:
        resolve_protocol(protocol).validate_profile(profile)
    return profile


def contract_groups(profile: dict) -> dict[str, list[str]]:
    """The verifier and selector share exactly one list of thinking rows."""
    binding = profile["contract"]
    groups = dict(binding.get("test_groups", {}))
    if thinking := binding.get("thinking_items"):
        if "thinking" in groups:
            raise ConfigError("profile_invalid", "thinking_items already defines group:thinking")
        groups["thinking"] = ["item:" + item for item in thinking]
    return groups


def definition_files(model: str, root: Path) -> list[str]:
    from .requirements import load_index

    profile = load_profile(model, root)
    directory = f"sources/requirements/{model}"
    index = load_index(model, root=root)
    return [f"profiles/{model}.yaml", profile["contract"]["provenance"], f"{directory}/index.yaml",
            *(f"{directory}/{rev}/items.yaml" for rev in index["documents"])]


def identity(model: str, root: Path | None = None, *, inputs: dict | None = None) -> dict:
    """Stable across target, subset and repeat. Per-scenario data is pinned separately."""
    root = root or workspace_root()
    profile = load_profile(model, root)
    files = definition_files(model, root)
    hashes = {p: inputs[p] if inputs is not None else hashlib.sha256(safe_path(root, p).read_bytes()).hexdigest()
              for p in files}
    binding = profile["contract"]
    return {"model_id": model, "vendor": binding["vendor"], "family": profile["family"],
            "release": binding["release"], "revision": binding["revision"],
            "protocol": profile["authority"]["stream_protocol"], "sha256": canonical_hash(hashes)}


def catalog(root: Path | None = None) -> dict:
    root = root or workspace_root()
    rows = []
    for path in sorted((root / "profiles").glob("*.yaml")):
        model = path.stem
        profile = load_profile(model, root)
        binding = profile["contract"]
        rows.append({"contract": identity(model, root), "status": profile["status"],
                     "case_files": binding["case_files"], "components": sorted(binding["components"]),
                     "suites": binding["suites"], "test_groups": contract_groups(profile), "thinking_items": binding.get("thinking_items", [])})
    return {"kind": "contract_catalog", "schema_version": SCHEMA_VERSION, "status": "ready", "endpoint_requests": 0,
            "default_model": DEFAULT_MODEL, "contracts": rows,
            "warning": "These are registered obligations. No deployment was contacted or certified."}
