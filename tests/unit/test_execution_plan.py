"""Frozen-plan integrity/drift tests never send HTTP or depend on a real service."""
from __future__ import annotations

import json
import shutil
from dataclasses import replace
from pathlib import Path

import pytest

from novita_self_test.execution_plan import create_plan, load_plan, verify_plan
from novita_self_test.config import ConfigError, ServiceAccess, canonical_hash
from novita_self_test.contracts import validate_contract

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def checkout(tmp_path):
    for name in ("src", "schemas", "eval", "knowledge", "profiles", "sources"):
        shutil.copytree(ROOT / name, tmp_path / name, ignore=shutil.ignore_patterns("__pycache__"))
    for name in ("pyproject.toml", "uv.lock"):
        shutil.copyfile(ROOT / name, tmp_path / name)
    return tmp_path


@pytest.fixture
def service():
    return ServiceAccess.from_dict({"model_family": "kimi-k31-pro", "base_url": "http://127.0.0.1:1/v1",
        "served_model": "fake", "api_key_env": "PLAN_TEST_KEY", "headers": {}, "think_mode": "opensource",
        "deployment_id": "fake-deployment", "runtime_id": "fake-runtime", "source_targets": []})


def reseal(plan):
    plan["plan_sha256"] = canonical_hash({key: value for key, value in plan.items() if key != "plan_sha256"})
    return plan


def test_target_bound_plan_roundtrips_and_preserves_exact_wire_units(checkout, service):
    plan = create_plan(model="kimi-k31-pro", selectors=["smoke"], service=service, root=checkout, max_requests=13)
    validate_contract(plan, "plan.schema.json")
    path = checkout / "plan.json"
    path.write_text(json.dumps(plan))
    assert load_plan(path) == plan
    prepared = verify_plan(plan, service, root=checkout)
    assert len(prepared) == plan["request_budget"] == len(plan["units"]) == 13
    for unit, row in zip(plan["units"], prepared):
        assert unit["request_sha256"] == canonical_hash(row[-2])
        assert unit["expect_sha256"] == canonical_hash(row[-1])


def test_oversized_target_bound_plan_rejects_before_expanding_requests(checkout, service, monkeypatch):
    from novita_self_test import execution_plan
    def forbidden(*args, **kwargs):
        pytest.fail("oversized plan materialized requests")
    monkeypatch.setattr(execution_plan, "prepare_steps", forbidden)
    with pytest.raises(ConfigError) as exc:
        create_plan(model="kimi-k31-pro", service=service, root=checkout, repeat=10**8, max_requests=2)
    assert exc.value.code == "request_budget_exceeded"


def test_discovery_plan_requires_explicit_target_before_execution(checkout, service):
    plan = create_plan(model="kimi-k31-pro", root=checkout)
    assert plan["executable"] is False
    assert plan["target"] is None
    with pytest.raises(ConfigError) as exc:
        verify_plan(plan, service, root=checkout)
    assert exc.value.code == "plan_target_required"


@pytest.mark.parametrize("mutate", [
    lambda p: p.update(request_budget=0),
    lambda p: p["cases"][0]["steps"][0]["expect"].update(status=500),
    lambda p: p["execution"].update(max_requests=1000),
    lambda p: p["units"][0].update(request_sha256="0" * 64),
])
def test_modified_plan_content_fails_integrity_without_trusting_budget(checkout, service, mutate):
    plan = create_plan(model="kimi-k31-pro", service=service, root=checkout)
    mutate(plan)
    with pytest.raises(ConfigError) as exc:
        verify_plan(plan, service, root=checkout)
    assert exc.value.code == "plan_integrity_invalid"


def test_rehashed_plan_cannot_replace_catalog_requests_or_oracles(checkout, service):
    plan = create_plan(model="kimi-k31-pro", service=service, root=checkout)
    plan["cases"][0]["steps"][0]["request"]["messages"][0]["content"] = "changed request"
    with pytest.raises(ConfigError) as exc:
        verify_plan(reseal(plan), service, root=checkout)
    assert exc.value.code == "plan_drift"


@pytest.mark.parametrize("path", [
    "src/novita_self_test/capability_runtime.py", "schemas/capability-case.schema.json",
    "profiles/kimi-k31-pro.yaml", "sources/provenance.yaml", "eval/constrain/cases.jsonl",
    "eval/fixtures/conversation_state/case-a-invalid-arguments.jsonl",
])
def test_file_byte_drift_is_rejected_even_if_semantics_are_identical(checkout, service, path):
    plan = create_plan(model="kimi-k31-pro", selectors=["共享-constrain-01", "工程验收27-01"], service=service, root=checkout)
    file = checkout / path
    file.write_bytes(file.read_bytes() + b"\n")
    with pytest.raises(ConfigError) as exc:
        verify_plan(plan, service, root=checkout)
    assert exc.value.code == "plan_drift"


@pytest.mark.parametrize("field,value", [
    ("base_url", "http://127.0.0.1:2/v1"), ("served_model", "different"), ("think_mode", "kimi"),
    ("headers", {"x-route": "changed"}), ("api_key_env", "OTHER_KEY"),
    ("deployment_id", "new-deployment"), ("runtime_id", "new-runtime"),
])
def test_public_target_identity_is_bound(checkout, service, field, value):
    plan = create_plan(model="kimi-k31-pro", service=service, root=checkout)
    with pytest.raises(ConfigError) as exc:
        verify_plan(plan, replace(service, **{field: value}), root=checkout)
    assert exc.value.code == "plan_target_mismatch"


def test_credentials_can_rotate_without_being_embedded_in_plan(checkout, service, monkeypatch):
    monkeypatch.setenv("PLAN_TEST_KEY", "synthetic-before-key")
    plan = create_plan(model="kimi-k31-pro", service=service, root=checkout)
    monkeypatch.setenv("PLAN_TEST_KEY", "synthetic-after-key")
    verify_plan(plan, service, root=checkout)
    assert "synthetic-before-key" not in json.dumps(plan)
    assert "synthetic-after-key" not in json.dumps(plan)


@pytest.mark.parametrize("variable,value", [("NVST_TOKEN_PARAM", "max_completion_tokens"), ("NO_PROXY", "different")])
def test_wire_or_transport_config_drift_is_rejected(checkout, service, monkeypatch, variable, value):
    monkeypatch.setenv("NVST_TOKEN_PARAM", "max_tokens")
    plan = create_plan(model="kimi-k31-pro", service=service, root=checkout)
    monkeypatch.setenv(variable, value)
    with pytest.raises(ConfigError) as exc:
        verify_plan(plan, service, root=checkout)
    assert exc.value.code == "plan_drift"


def test_plan_relocation_between_identical_checkouts_is_supported(checkout, service, tmp_path):
    plan = create_plan(model="kimi-k31-pro", service=service, root=checkout)
    clone = tmp_path.parent / (tmp_path.name + "-relocated")
    shutil.copytree(checkout, clone)
    assert len(verify_plan(plan, service, root=clone)) == 13


def test_freeze_rejects_case_object_stale_before_file_hash_snapshot(checkout, service):
    from novita_self_test.execution_plan import _freeze
    from novita_self_test.case_catalog import load_cases
    selected = [case for case in load_cases(checkout) if case["id"] == "共享-constrain-01"]
    path = checkout / selected[0]["file"]
    path.write_text(path.read_text().replace("北京今天天气怎么样？", "上海今天天气怎么样？"))
    with pytest.raises(ConfigError) as exc:
        _freeze(selected, model="kimi-k31-pro", repeat=1, service=service, max_requests=2, timeout=120, root=checkout)
    assert exc.value.code == "plan_drift"


def test_loaded_plan_does_not_allow_non_json_constants_or_unknown_fields(tmp_path):
    path = tmp_path / "invalid.json"
    for text in ('{"request_budget":NaN}', '{"kind":"endpoint_plan","unknown":true}'):
        path.write_text(text)
        with pytest.raises(ConfigError) as exc:
            load_plan(path)
        assert exc.value.code == "plan_invalid"


def _access(think_mode):
    from novita_self_test.config import ServiceAccess
    return ServiceAccess.from_dict({"model_family": "kimi-k31-pro", "base_url": "http://127.0.0.1:1/v1",
                                    "served_model": "m", "api_key_env": "NO_KEY", "headers": {},
                                    "think_mode": think_mode})


def test_a_dialect_that_cannot_carry_keep_is_refused_before_any_request():
    """`opensource` sends reasoning_effort and never thinking.keep.

    Letting the preserve-thinking case run in that dialect would report a pass
    for a request that never carried the field under test.
    """
    with pytest.raises(ConfigError) as exc:
        create_plan(model="kimi-k31-pro", selectors=["共享-normalize-02"], service=_access("opensource"))
    assert exc.value.code == "thinking_dialect_mismatch"
    assert exc.value.expected == {"think_mode": "kimi"}
    assert exc.value.actual["affected_cases"] == ["共享-normalize-02"]


def test_the_dialect_guard_does_not_block_unrelated_cases():
    # Relative checks and canonical smoke probes still support both dialects.
    plan = create_plan(model="kimi-k31-pro", selectors=["共享-sample-02"], service=_access("opensource"))
    assert plan["request_budget"] == 1


def test_platform_prompt_counts_do_not_grade_an_opensource_counter():
    ids = ["工程验收3-01", "工程验收58-03", "共享-render-01"]
    with pytest.raises(ConfigError) as exc:
        create_plan(model="kimi-k31-pro", selectors=ids, service=_access("opensource"))
    assert exc.value.code == "thinking_dialect_mismatch"
    assert exc.value.actual["affected_cases"] == sorted(ids)
    plan = create_plan(model="kimi-k31-pro", selectors=ids, service=_access("kimi"))
    assert plan["request_budget"] == 5


def test_the_supported_dialect_plans_the_keep_case():
    plan = create_plan(model="kimi-k31-pro", selectors=["共享-normalize-02"], service=_access("kimi"))
    assert plan["request_budget"] == 1


def test_reviewed_thinking_group_is_exact_and_uses_budget(service):
    target = replace(service, think_mode="kimi")
    explicit = [f"item:工程验收{n}" for n in (0, 1, 3, 10, 11, 12, 25, 38, 58, 59)]
    group = create_plan(model="kimi-k31-pro", selectors=["group:thinking"], service=target,
                        max_requests=39, max_output_tokens=32967)
    manual = create_plan(model="kimi-k31-pro", selectors=explicit, service=target, max_requests=39)
    assert group["units"] == manual["units"]
    assert group["selection"]["requested_items"] == [s[5:] for s in explicit]
    assert group["opt_in_cases"] == ["共享-assemble-01"]
    assert group["execution"]["max_output_tokens"] == group["max_output_tokens_budget"] == 32967
    assert group["output_budget"] == {"explicit_tokens": 32967, "default_tokens": 0, "default_cases": []}
    assert len(verify_plan(group, target)) == 39
    group["selection"]["select"] = ["tag:thinking"]
    with pytest.raises(ConfigError, match="output|frozen"):
        verify_plan(reseal(group), target)


def test_group_union_intersection_and_exclusion_are_model_scoped():
    model = "kimi-k31-pro"
    group = create_plan(model=model, selectors=["all"], filters=["group:thinking", "stage:assemble"])
    assert [c["id"] for c in group["cases"]] == ["共享-assemble-01"]
    difference = create_plan(model=model, selectors=["group:thinking", "group:smoke"], excludes=["group:thinking"])
    smoke = create_plan(model=model, selectors=["smoke"])
    ids = lambda p: {c["id"] for c in p["cases"]}
    assert ids(difference) == ids(smoke) - ids(create_plan(model=model, selectors=["group:thinking"]))
    with pytest.raises(ConfigError) as exc:
        create_plan(model=model, selectors=["group:misspelled"])
    assert exc.value.code == "selector_not_found"


def test_omitted_token_cap_is_an_explicit_estimate(service):
    p = create_plan(model="kimi-k31-pro", service=replace(service, think_mode="kimi"),
                    selectors=["item:工程验收2"], max_requests=2, max_output_tokens=131073)
    assert p["output_budget"] == {"explicit_tokens": 1, "default_tokens": 131072,
                                   "default_cases": ["工程验收2-01"]}
    assert p["max_output_tokens_budget"] == 131073
    assert verify_plan(p, replace(service, think_mode="kimi"))[1].expect["completion_accounting"] == "pending_channel_prefix"


def test_output_ceiling_counts_candidates_and_repeats_before_materializing(service, monkeypatch):
    from novita_self_test import execution_plan
    monkeypatch.setattr(execution_plan, "prepare_steps", lambda *a, **kw: pytest.fail("materialized over budget"))
    for limit, code in ((255, "output_budget_exceeded"), (-1, "output_budget_invalid"), (True, "output_budget_invalid")):
        with pytest.raises(ConfigError) as exc:
            create_plan(model="kimi-k31-pro", service=replace(service, think_mode="kimi"),
                        selectors=["共享-validate-02"], repeat=2, max_requests=2, max_output_tokens=limit)
        assert exc.value.code == code


def test_presentation_only_drift_blocks_execution_but_allows_evidence_comparison(checkout, service):
    from novita_self_test.report_comparison import compare, scenario_bindings

    def snapshot():
        p = create_plan(model="kimi-k31-pro", selectors=["共享-constrain-01"], service=service, root=checkout)
        steps = verify_plan(p, service, root=checkout)
        bindings = scenario_bindings(p, steps)
        return p, {"run_dir": "fixture", "model": p["model"], "contract": p["contract"],
                   "target": p["target"], "producer": p["producer"], "scenario_inputs": bindings,
                   "scenario_sha256": {k: canonical_hash(v) for k, v in bindings.items()},
                   "results": [{**u, "status": "passed"} for u in p["units"]]}

    first, a = snapshot()
    cli = checkout / "src/novita_self_test/cli.py"
    cli.write_text(cli.read_text() + "\n# display wording changed\n")
    with pytest.raises(ConfigError) as exc:
        verify_plan(first, service, root=checkout)
    assert exc.value.code == "plan_drift"
    _, b = snapshot()
    assert a["producer"] != b["producer"] and a["scenario_inputs"] == b["scenario_inputs"]
    result = compare(a, b)
    validate_contract(result, "comparison.schema.json")
    assert result["status"] == "passed" and result["changes"][0]["transition"] == "unchanged"

    oracle = checkout / "src/novita_self_test/capability_runtime.py"
    oracle.write_text(oracle.read_text() + "\n# the evaluator changed\n")
    _, c = snapshot()
    assert compare(b, c)["changes"][0]["reason"] == "evaluation_changed"
    assert compare(b, c)["status"] == "incomplete"
    for part in ("requests", "assertions", "specification"):
        changed = json.loads(json.dumps(a))
        key = next(iter(changed["scenario_inputs"]))
        changed["scenario_inputs"][key][part] = "e" * 64
        assert compare(a, changed)["changes"][0]["reason"] == "inconsistent_semantic_identity"
        changed["scenario_sha256"][key] = canonical_hash(changed["scenario_inputs"][key])
        assert compare(a, changed)["changes"][0]["reason"] == part + "_changed"


def test_yaml_cache_is_content_keyed_isolated_and_command_local(tmp_path, monkeypatch):
    import yaml
    from novita_self_test.model_contract import contract_reads, read_yaml

    path = tmp_path / "profile.yaml"
    path.write_text("features: [original]")
    loads = []
    parse = yaml.safe_load
    def count(value):
        loads.append(value)
        return parse(value)
    monkeypatch.setattr(yaml, "safe_load", count)
    with contract_reads():
        read_yaml(path)["features"].append("mutated")
        assert read_yaml(path)["features"] == ["original"]
        assert len(loads) == 1
        path.write_text("features: [modified]")
        assert read_yaml(path)["features"] == ["modified"]
        assert len(loads) == 2
    with contract_reads():
        assert read_yaml(path)["features"] == ["modified"]
        assert len(loads) == 3


@pytest.mark.parametrize("alias", ["max_tokens", "max_completion_tokens"])
def test_attachment_replay_uses_literal_fields_and_tracks_redactions(service, monkeypatch, alias):
    from collections import Counter
    from novita_self_test.case_catalog import load_cases
    from novita_self_test.request_preparation import materialize_step
    monkeypatch.setenv("NVST_TOKEN_PARAM", alias)
    service = replace(service, think_mode="kimi")
    cases = [c for c in load_cases() if "attachment" in c["tags"]]
    assert len(cases) == 37
    documents = {}
    seen = Counter()
    for c in cases:
        src = c["source"]
        if src["path"] not in documents:
            documents[src["path"]] = list(map(json.loads, (ROOT / src["path"]).read_bytes().splitlines()))
        rows = documents[src["path"]]
        k = int(src["test"].split()[-1])
        image = "image" in c["tags"]
        original = rows[k-1] if image else next(r for r in rows if r["line"] == k)
        expected = original["transformed_request" if image else "request"]
        step = c["steps"][0]
        wire = materialize_step(step, c, service, c["modes"][0], ROOT)
        assert canonical_hash(wire) == canonical_hash({**expected, "model": service.served_model})
        redacted = k == 4 if image else k in (20, 24, 29, 101)
        fidelity = "redacted" if redacted else "source"
        assert "attachment-" + fidelity in c["tags"] and src["attachment"]["fidelity"] == fidelity
        seen[fidelity] += 1
        if not image:
            assert step["expect"]["tools"] == "required" and step["expect"]["finish_reason"] == "tool_calls"
        else:
            assert step["expect"]["finish_reason"] == original["expected_finish_reason"]
        if not image and k == 0:
            assert "max_tokens" not in wire and "stream" not in wire and c["max_output_tokens"] == 131072
        if not image and k == 101:
            assert wire["stream"] is False and wire["stream_options"]["include_usage"] is True
            assert wire["max_completion_tokens"] == 16384 and "max_tokens" not in wire
            with pytest.raises(ConfigError, match="reviewed attachment"):
                materialize_step({**step, "token_parameter": "max_tokens"}, c, service, "nonstream", ROOT)
    assert seen == {"source": 32, "redacted": 5}


def test_redacted_receipt_needs_exact_frozen_fixture(service):
    from novita_self_test.config import redact
    from novita_self_test.saved_run import _request_matches
    service = replace(service, think_mode="kimi")
    plan = create_plan(model=service.model_family, selectors=["工程验收27-01"], service=service)
    request = verify_plan(plan, service)[0].request
    unit = plan["units"][0]
    assert canonical_hash(request) != canonical_hash(redact(request))
    receipt = {"request": redact(request), "request_sha256": canonical_hash(request)}
    assert _request_matches(receipt, plan, unit)
    wrong = {**receipt, "request": {**receipt["request"], "model": "different"}}
    assert not _request_matches(wrong, plan, unit)
    assert not _request_matches(receipt, plan, {**unit, "binding_sha256": canonical_hash({})})
    path = plan["cases"][0]["steps"][0]["request_fixture"]
    plan["inputs"][path] = "0"*64
    assert not _request_matches(receipt, plan, unit)
