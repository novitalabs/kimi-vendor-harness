"""Official acceptance items: the document's own rows, bound to witness cases.

This module owns the join between an official requirement and the endpoint cases
that can fail it. It never names an engine source file: a session reads the
requirement text and the pipeline page, then finds the code itself.
"""

from __future__ import annotations

import difflib
import fnmatch
import json
import re
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError

from .config import ConfigError, find_secret, safe_path, workspace_root
from .contracts import SCHEMA_VERSION
from .model_contract import check_key, load_profile, read_yaml, contract_groups

# The stages a requirement can land on. These are the pages under
# knowledge/pipeline/ and the `stage` values in knowledge/failures.yaml, so a
# failing row, a failing case and a failing code all resolve to the same doc.
# `authoring` is deliberately absent: it describes a broken case or plan, which
# fires before any request is sent and owns no pipeline step.
STAGES = ("validate", "normalize", "render", "constrain", "sample",
          "tool", "structured", "assemble", "usage", "component")


def registry_path(model: str, revision: str, root: Path | None = None) -> Path:
    root = (root or workspace_root()).resolve()
    if not isinstance(revision, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", revision):
        raise ConfigError("requirements_invalid", "invalid document directory")
    return safe_path(root, f"sources/requirements/{check_key(model)}/{revision}/items.yaml")


def load_index(model: str, *, root: Path | None = None) -> dict[str, Any]:
    """Read which document revisions make up one model's acceptance surface."""
    root = (root or workspace_root()).resolve()
    path = safe_path(root, f"sources/requirements/{check_key(model)}/index.yaml")
    index = read_yaml(path)
    for key in ("primary", "documents"):
        if key not in index:
            raise ConfigError("requirements_invalid", f"{path.name} needs {key}", path=[key])
    if (index.get("model") != model or not isinstance(index["documents"], list)
            or not all(isinstance(v, str) for v in index["documents"])
            or len(set(index["documents"])) != len(index["documents"])):
        raise ConfigError("requirements_invalid", "index needs a matching model and unique document revisions")
    if index["primary"] not in index["documents"]:
        raise ConfigError("requirements_invalid", "primary revision is not listed in documents")
    for revision in index["documents"]:
        if not registry_path(model, revision, root).is_file():
            raise ConfigError("requirements_invalid", f"missing requirement registry for {revision}")
    return index


def load_documents(model: str, *, root: Path | None = None) -> list[dict[str, Any]]:
    """Load every registry listed in the model index, in declaration order."""
    root = (root or workspace_root()).resolve()
    index = load_index(model, root=root)
    documents = [load_items(model, revision, root=root) for revision in index["documents"]]
    _bind_shared_checks(documents)
    return documents


def _bind_shared_checks(documents: list[dict]) -> None:
    """Compile positive ownership into exclusions only where two rows share a case."""
    items = {item["id"]: item for doc in documents for item in doc["items"]}
    owners: dict[str, dict[str, set[str]]] = {}
    for key, item in items.items():
        for witness in item.get("witnesses", []):
            for code in item.get("assertions", []):
                owners.setdefault(witness, {}).setdefault(code, set()).add(key)
    for key, item in items.items():
        children = item.get("aggregate_of", [])
        if children:
            rows = [items.get(child, {}) for child in children]
            if (item.get("witnesses") or item.get("assertions") or item["entry"] != "wire"
                    or any(c.get("entry") != "wire" or c.get("aggregate_of") or not c["mandatory"] for c in rows)
                    or item["coverage"] == "wired" and any(c["coverage"] != "wired" for c in rows)):
                raise ConfigError("requirements_invalid", "aggregate requires distinct mandatory leaf wire rows")
            item["witnesses"] = list(dict.fromkeys(w for c in rows for w in c.get("witnesses", [])))
        scope = set(children or [key])
        for witness in item.get("witnesses", []):
            others = [code for code, ids in owners.get(witness, {}).items() if ids.isdisjoint(scope)]
            if others:
                item.setdefault("other_assertions", {})[witness] = sorted(others)


def _read_registry(path: Path) -> dict[str, Any]:
    try:
        return read_yaml(path)
    except ConfigError as exc:
        raise ConfigError("requirements_invalid", f"cannot read requirement items: {path}") from exc


def load_items(model: str, revision: str, *, root: Path | None = None) -> dict[str, Any]:
    """Load and structurally validate one document revision's item registry."""
    root = (root or workspace_root()).resolve()
    path = registry_path(model, revision, root)
    try:
        schema = json.loads((root / "schemas/requirement-items.schema.json").read_text(encoding="utf-8"))
        Draft202012Validator.check_schema(schema)
    except (OSError, ValueError, SchemaError) as exc:
        raise ConfigError("requirements_invalid", "invalid requirement items schema") from exc
    registry = _read_registry(path)
    error = next(Draft202012Validator(schema).iter_errors(registry), None)
    if error:
        location = "/".join(str(part) for part in error.absolute_path) or "$"
        raise ConfigError("requirements_invalid", f"{path.name} {location}: {error.message}")
    if registry["model"] != model:
        raise ConfigError("requirements_invalid", f"registry model {registry['model']} does not match {model}")
    if secret := find_secret(registry):
        raise ConfigError("credential_material_forbidden", f"{path}: {secret}")
    registry["_path"] = path.relative_to(root).as_posix()
    return registry


def validate_bindings(registry: dict[str, Any], cases: list[dict], *, root: Path | None = None) -> list[dict]:
    """Semantic checks the schema cannot express: witnesses exist, coverage is honest."""
    root = (root or workspace_root()).resolve()
    problems: list[dict] = []
    known_cases = {case["id"]: case for case in cases}
    seen: set[str] = set()
    profile = load_profile(registry["model"], root)
    binding = profile["contract"]
    provenance = set(read_yaml(safe_path(root, binding["provenance"])).get("sources", {}))
    reference = profile["authority"]["api_contract"]
    if reference and reference not in {f"{binding['provenance']}#{key}" for key in provenance}:
        problems.append(_problem("requirements_invalid", "API contract must reference this model's provenance",
                                 path=["authority", "api_contract"]))

    if registry["document"]["source"] not in provenance:
        problems.append(_problem("requirements_invalid", "document source is not a provenance key",
                                 expected=sorted(provenance), actual=registry["document"]["source"],
                                 path=["document", "source"]))
    for index, item in enumerate(registry["items"]):
        where = ["items", index]
        if (profile["authority"]["stream_protocol"] == "kimi-stream-k31"
                and not item["id"].startswith(("工程验收", "精度验收-"))):
            problems.append(_problem("requirements_invalid", "Kimi row id is outside the acceptance families",
                                     path=[*where, "id"]))
        method = item.get("method") or ""
        if method == "KVV（Kimi-Vendor-Verifier）" and not item.get("benchmark"):
            problems.append(_problem("requirements_invalid", "native benchmark requires an explicit job",
                                     path=[*where, "benchmark"]))
        if item.get("benchmark") and (item["entry"] != "external" or not binding["suites"]
                                      or method != "KVV（Kimi-Vendor-Verifier）"
                                      or (item["benchmark"]["task"] == "beam") != (item["benchmark"]["sheet_max_tokens"] is None)):
            problems.append(_problem("requirements_invalid", "benchmark requires a vendor-owned external entry",
                                     path=[*where, "benchmark"]))
        if method.startswith("KVV:") and method[4:] not in binding["suites"]:
            problems.append(_problem("requirements_invalid", "suite is not bound to this contract",
                                     path=[*where, "method"]))
        if item["id"] in seen:
            problems.append(_problem("requirements_invalid", "duplicate item id", actual=item["id"], path=[*where, "id"]))
        seen.add(item["id"])
        witnesses = item.get("witnesses") or []
        for offset, case_id in enumerate(witnesses):
            if case_id not in known_cases:
                problems.append(_problem("requirements_invalid", "witness case does not exist",
                                         actual=case_id, path=[*where, "witnesses", offset]))
        for conflict in item.get("conflicts", []):
            name = conflict["case"]
            if name not in witnesses or any(i >= len(known_cases.get(name, {}).get("steps", []))
                                            for i in conflict["steps"]):
                problems.append(_problem("requirements_invalid", "conflict must bind actual witness steps",
                                         path=[*where, "conflicts"]))
        checked = set()
        for offset, rule in enumerate(item.get("model_checks", [])):
            case_id, step = rule["case"], rule.get("step", 0)
            steps = known_cases.get(case_id, {}).get("steps", [])
            if (item["entry"] != "wire" or item["coverage"] != "partial" or case_id not in witnesses
                    or (case_id, step) in checked or step >= len(steps)
                    or steps[step]["expect"].get("status") != 200):
                problems.append(_problem("requirements_invalid",
                                         "a model check needs a unique successful witness step on a partial wire row",
                                         actual=[case_id, step], path=[*where, "model_checks", offset]))
            checked.add((case_id, step))
        stage = item.get("stage")
        if item["entry"] == "wire":
            # The stage tag is what turns a failure into a place to look: the
            # row names the pipeline step it lands on, and that step has a page
            # under knowledge/pipeline/. A wire row without one cannot route a
            # symptom anywhere, so it is a registry defect rather than a style
            # choice. `null` is allowed only where no stage owns the requirement.
            if "stage" not in item:
                problems.append(_problem("requirements_invalid",
                                         "a wire item must name the pipeline stage it lands on",
                                         expected=list(STAGES), path=[*where, "stage"]))
            elif stage is not None and stage not in STAGES:
                problems.append(_problem("requirements_invalid", "unknown pipeline stage",
                                         expected=list(STAGES), actual=stage, path=[*where, "stage"]))
        elif stage is not None:
            problems.append(_problem("requirements_invalid",
                                     "an external item has no pipeline stage to land on",
                                     actual=stage, path=[*where, "stage"]))
        if item["entry"] == "wire":
            # `wired` claims the endpoint surface is fully exercised. `partial`
            # keeps the witnesses that do exist while stating what is still
            # missing, so a row is never silently upgraded to complete.
            if item["coverage"] in {"wired", "partial"} and not witnesses:
                problems.append(_problem("requirements_invalid", "a exercised item needs witness cases",
                                         path=[*where, "witnesses"]))
            if item["coverage"] == "gap" and witnesses:
                problems.append(_problem("requirements_invalid", "a gap cannot also claim witness cases",
                                         actual=witnesses, path=[*where, "witnesses"]))
        else:
            if witnesses:
                problems.append(_problem("requirements_invalid", "external items are not witnessed by endpoint cases",
                                         actual=witnesses, path=[*where, "witnesses"]))
            if not item.get("method") and not item.get("official_result"):
                problems.append(_problem("requirements_invalid", "external items need a method or an official result",
                                         path=[*where, "method"]))
        if item["coverage"] == "gap":
            if not item.get("gap_reason"):
                problems.append(_problem("requirements_invalid", "a gap needs a reason", path=[*where, "gap_reason"]))
        elif item.get("gap_reason"):
            problems.append(_problem("requirements_invalid", "only gaps carry a reason", path=[*where, "gap_reason"]))
        if item["coverage"] == "partial" and not item.get("notes"):
            problems.append(_problem("requirements_invalid", "partial coverage must say what is missing",
                                     path=[*where, "notes"]))
    return problems


def _problem(code: str, message: str, *, expected: Any = None, actual: Any = None,
             path: list[str | int] | None = None) -> dict[str, Any]:
    return {"code": code, "message": message, "expected": expected, "actual": actual, "path": path or []}


def unmapped_cases(documents: list[dict[str, Any]], cases: list[dict]) -> list[str]:
    """Endpoint cases no requirement item can fail. Reported, never gating."""
    mapped = {case_id for document in documents for item in document["items"]
              for case_id in item.get("witnesses") or []}
    return sorted(case["id"] for case in cases if case["id"] not in mapped)


def acceptance_gaps(documents: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Mandatory requirements this repository cannot exercise.

    This is data, not a lint failure. Some of them are permanently out of reach
    for an endpoint harness (platform accounting, closed-source benchmarks); a
    hard error would only teach maintainers to demote `mandatory`, which is the
    failure mode the flag exists to prevent. They are reported on every validate
    and roll up into `gate_summary` instead.
    """
    return [{"id": item["id"], "revision": document["document"]["revision"],
             "group": item["group"], "entry": item["entry"], "coverage": item["coverage"],
             "stage": item.get("stage"),
             "reason": item.get("gap_reason"), "notes": item.get("notes"), "method": item.get("method")}
            for document in documents for item in document["items"]
            if item["mandatory"] and item["coverage"] in {"gap", "partial"}]


def validate_documents(documents: list[dict[str, Any]], cases: list[dict], *,
                       root: Path | None = None) -> list[dict]:
    """Validate every registry, and that item ids are unique across documents."""
    problems: list[dict] = []
    seen: dict[str, str] = {}
    for document in documents:
        revision = document["document"]["revision"]
        for problem in validate_bindings(document, cases, root=root):
            problems.append({**problem, "path": [document["_path"], *problem["path"]]})
        for item in document["items"]:
            owner = seen.get(item["id"])
            if owner is not None:
                problems.append(_problem("requirements_invalid", "item id repeats across documents",
                                         expected=owner, actual=item["id"],
                                         path=[document["_path"], "items", item["id"]]))
            seen[item["id"]] = revision
    if documents:
        profile = load_profile(documents[0]["model"], root)
        from .case_catalog import matches

        for name, selectors in contract_groups(profile).items():
            for selector in selectors:
                known = (any(fnmatch.fnmatchcase(key, selector[5:]) for key in seen)
                         if selector.startswith("item:") else any(matches(case, selector) for case in cases))
                if not known:
                    problems.append(_problem("requirements_invalid", "unknown test group member",
                                             actual=selector, path=["contract", "test_groups", name]))
        for item_id in profile["contract"].get("thinking_items", []):
            if item_id not in seen:
                problems.append(_problem("requirements_invalid", "thinking group references an unknown item",
                                         actual=item_id, path=["contract", "thinking_items"]))
    return problems


def resolve_document_selectors(model: str, *, root: Path | None = None) -> list[dict[str, Any]]:
    """All items flattened across documents, each tagged with its document."""
    rows = []
    for document in load_documents(model, root=root):
        for item in document["items"]:
            rows.append({**item, "revision": document["document"]["revision"],
                         "document_source": document["document"]["source"]})
    return rows


def resolve_item_selectors(selectors: list[str] | None, documents: list[dict[str, Any]],
                           cases: list[dict]) -> tuple[list[str], list[str]]:
    """Expand ``item:<id|glob>`` selectors into witness case ids.

    Returns ``(remaining_selectors, expanded_case_ids)``. Non-item selectors pass
    through untouched so union/filter/exclude semantics stay in case_catalog.
    """
    index: dict[str, dict[str, Any]] = {}
    for document in documents:
        for item in document["items"]:
            index.setdefault(item["id"], item)
    values = sorted(index)
    remaining: list[str] = []
    expanded: list[str] = []
    known_cases = {case["id"] for case in cases}
    for selector in selectors or []:
        if not selector.startswith("item:"):
            remaining.append(selector)
            continue
        wanted = selector[len("item:"):]
        matched = [value for value in values if value == wanted or fnmatch.fnmatchcase(value, wanted)]
        if not matched:
            raise ConfigError("selector_not_found", f"item selector matched no requirement item: {selector}",
                              actual=selector,
                              expected={"suggestions": difflib.get_close_matches(wanted, values, n=5, cutoff=.5),
                                        "item_values": values}, path=["select"])
        unreachable = []
        witnesses_for_selector = []
        for item_id in matched:
            item = index[item_id]
            witnesses = item.get("witnesses") or []
            if not witnesses:
                unreachable.append((item_id, item["coverage"], item["entry"], item.get("method")))
                continue
            witnesses_for_selector.extend(case_id for case_id in witnesses if case_id in known_cases)
        if unreachable and not witnesses_for_selector:
            # A plan that silently selects zero cases for an accuracy row hides
            # the gap; refuse instead.
            raise ConfigError("item_not_witnessed",
                              f"requirement item has no endpoint witness case: {unreachable[0][0]}",
                              actual=selector,
                              expected={"items": [{"id": entry[0], "coverage": entry[1], "entry": entry[2],
                                                   "method": entry[3]} for entry in unreachable]},
                              path=["select"])
        expanded.extend(witnesses_for_selector)
    return remaining, expanded


def items_for_plan(documents: list[dict[str, Any]], selected_case_ids: set[str]) -> list[dict[str, Any]]:
    """Project the registries into plan/report rows for the witnesses in this selection."""
    rows = []
    for document in documents:
        for item in document["items"]:
            witnesses = item.get("witnesses") or []
            selected = [case_id for case_id in witnesses if case_id in selected_case_ids]
            rows.append({
                "id": item["id"], "revision": document["document"]["revision"],
                "document_source": document["document"]["source"],
                "group": item["group"], "mandatory": item["mandatory"],
                "entry": item["entry"], "coverage": item["coverage"],
                "stage": item.get("stage"), "source": item["source"],
                "requirement": item["requirement"], "official_result": item.get("official_result"),
                "method": item.get("method"), "gap_reason": item.get("gap_reason"),
                "witnesses": witnesses, "selected_witnesses": selected,
                **{key: item[key] for key in ("aggregate_of", "other_assertions", "conflicts") if key in item},
            })
    return rows


def validate_report(model: str, *, root: Path | None = None) -> dict[str, Any]:
    """Zero-traffic validation report for every registry of one model."""
    from .case_catalog import load_cases

    root = (root or workspace_root()).resolve()
    documents = load_documents(model, root=root)
    cases = load_cases(root, model=model)
    problems = validate_documents(documents, cases, root=root)
    return {
        "schema_version": SCHEMA_VERSION, "kind": "requirement_lint",
        "status": "failed" if problems else "passed", "endpoint_requests": 0, "model": model,
        "documents": [{"revision": document["document"]["revision"],
                       "source": document["document"]["source"],
                       "path": document["_path"],
                       "items": len(document["items"])}
                      for document in documents],
        "coverage": dict(sorted(_coverage_counts(documents).items())),
        "mandatory_gaps": acceptance_gaps(documents),
        "unmapped_cases": unmapped_cases(documents, cases),
        "problems": problems,
        "warning": "Registry validation only. An unmapped case is not an error; a mandatory gap is a real "
                   "hole in the acceptance surface and is reported by every gate summary.",
    }


def _coverage_counts(documents: list[dict[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for document in documents:
        for item in document["items"]:
            counts[item["coverage"]] = counts.get(item["coverage"], 0) + 1
    return counts
