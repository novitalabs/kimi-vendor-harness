"""The failure-code registry must describe the source exactly, in both directions."""

from __future__ import annotations

import ast
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
REGISTRY = ROOT / "knowledge/failures.yaml"
# The pipeline directory is the authority on which stages exist.
STAGES = {path.stem for path in (ROOT / "knowledge/pipeline").glob("*.md") if path.stem != "README"} | {"authoring"}


def emitted_codes() -> dict[str, set[str]]:
    """Every code literal the package can emit, grouped by emitting family."""
    found: dict[str, set[str]] = {"problem": set(), "config": set(), "wire": set(), "error": set()}
    for path in sorted((ROOT / "src/novita_self_test").glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        local = {node.name for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else None
            if name not in {"issue", "add", "error_result", "ConfigError", "WireIssue"}:
                continue
            if name == "add" and name not in local:
                continue  # A same-named method on another object is not our closure.
            index = 1 if name == "error_result" else 0
            if len(node.args) <= index:
                continue
            value = node.args[index]
            if not (isinstance(value, ast.Constant) and isinstance(value.value, str)):
                continue
            family = {"issue": "problem", "add": "problem", "error_result": "error",
                      "ConfigError": "config", "WireIssue": "wire"}[name]
            found[family].add(value.value)
    return found


def registered() -> dict[str, dict[str, str]]:
    value = yaml.safe_load(REGISTRY.read_text(encoding="utf-8"))
    return {row["code"]: row for row in value["codes"]}


def test_every_emitted_code_is_registered():
    known = registered()
    missing = sorted(f"{family}:{code}"
                     for family, codes in emitted_codes().items() for code in codes if code not in known)
    assert not missing, "unregistered failure codes: " + ", ".join(missing)


def test_every_registered_code_is_emitted():
    emitted = {code for codes in emitted_codes().values() for code in codes}
    stale = sorted(code for code in registered() if code not in emitted)
    assert not stale, "registered codes no source site emits: " + ", ".join(stale)


def test_registry_family_matches_the_emitting_site():
    # One code may legitimately be raised by more than one family (a schema
    # problem surfaced both as a lint issue and a ConfigError, for example).
    # The registry records the primary family; it must be one that emits it.
    known = registered()
    families: dict[str, set[str]] = {}
    for family, codes in emitted_codes().items():
        for code in codes:
            families.setdefault(code, set()).add(family)
    mismatched = [f"{code}: registry says {row['family']}, source emits as {sorted(families[code])}"
                  for code, row in known.items() if code in families and row["family"] not in families[code]]
    assert not mismatched, "; ".join(sorted(mismatched))


def test_every_registered_code_names_a_real_pipeline_stage():
    bad = sorted(f"{row['code']} -> {row['stage']}" for row in registered().values() if row["stage"] not in STAGES)
    assert not bad, "codes name an unknown stage: " + ", ".join(bad)


def test_every_stage_a_code_names_has_a_page():
    pages = {path.stem for path in (ROOT / "knowledge/pipeline").glob("*.md") if path.stem != "README"}
    named = {row["stage"] for row in registered().values()}
    # `authoring` is the pre-request family, documented in the pipeline README
    # rather than a page of its own.
    assert named - pages == {"authoring"}, "codes point at stages with no page: " + ", ".join(sorted(named - pages - {"authoring"}))
