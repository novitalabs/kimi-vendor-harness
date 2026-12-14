from __future__ import annotations

import json
from pathlib import Path

import pytest

from novita_self_test.case_catalog import build_plan, load_cases, load_profile, read_request, select_cases
from novita_self_test.config import ConfigError

ROOT = Path(__file__).resolve().parents[2]


def test_capability_cases_have_unique_ids_sources_and_knowledge() -> None:
    cases = load_cases(ROOT)
    ids = {case["id"] for case in cases}
    assert len(ids) == len(cases)
    assert {"工程验收56-02", "共享-constrain-01"} <= ids
    assert all(case["scope"] == "endpoint" and case["request_budget"] > 0 for case in cases)
    assert "prompt_rendering.parser_vectors" not in ids


def test_output_budget_counts_candidates_steps_modes_and_repeats_separately():
    case = select_cases(load_cases(ROOT), ["共享-validate-02"])[0]
    plan = build_plan([case], model="kimi-k31-pro")
    assert plan["request_budget"] == 1 and plan["max_output_tokens_budget"] == 128
    case["modes"] = ["nonstream", "stream"]
    case["steps"].append({"request": {"messages": [{"role": "user", "content": "OK"}]},
                          "expect": {"status": 200}})
    plan = build_plan([case], model="kimi-k31-pro", repeat=3)
    assert plan["request_budget"] == 2 * 2 * 3
    assert plan["max_output_tokens_budget"] == (2 + 1) * 2 * 3 * 64
    case["steps"][0]["request"]["n"] = 2.0
    with pytest.raises(ConfigError, match="multi_candidate"):
        build_plan([case], model="kimi-k31-pro")


def test_selectors_are_capability_and_tag_oriented() -> None:
    cases = load_cases(ROOT)
    assert {case["id"] for case in select_cases(cases, ["tool_call/choice"])} >= {
        "工程验收56-02", "共享-constrain-01"
    }
    assert all("smoke" in case["tags"] for case in select_cases(cases, ["smoke"]))
    with pytest.raises(ConfigError, match="matched no case"):
        select_cases(cases, ["does-not-exist"])


def test_plan_is_bounded_and_endpoint_only() -> None:
    cases = select_cases(load_cases(ROOT), ["smoke"])
    plan = build_plan(cases, model="kimi-k31-pro", root=ROOT)
    assert plan["request_budget"] == sum(case["request_budget"] for case in cases)
    assert plan["retries"] == 0
    assert all(case["scope"] == "endpoint" and not case["missing_requirements"] for case in plan["cases"])
    assert plan["request_budget"] == 13
    assert len(plan["cases"]) == 9


def test_long_history_oracle_matches_fixture_metadata() -> None:
    cases = {case["id"]: case for case in load_cases(ROOT)}
    fixture = json.loads((ROOT / "eval/fixtures/conversation_state/case-a-invalid-arguments.jsonl").read_text().splitlines()[0])
    assert cases["工程验收27-01"]["steps"][0]["expect"]["forbidden_arguments"] == fixture["forbidden_arguments"][0]


def test_profile_claims_gate_the_cases_that_depend_on_them(tmp_path) -> None:
    import shutil
    import yaml
    for name in ("schemas", "eval", "knowledge", "profiles", "sources"):
        shutil.copytree(ROOT / name, tmp_path / name)
    path = tmp_path / "profiles/kimi-k31-pro.yaml"
    profile = yaml.safe_load(path.read_text())
    profile["efforts"]["low"] = {"expectation": "unsupported", "evidence": ["test fixture"]}
    path.write_text(yaml.safe_dump(profile))
    plan = build_plan(select_cases(load_cases(tmp_path), ["工程验收58-01"]), model="kimi-k31-pro", root=tmp_path)
    assert plan["request_budget"] == 0
    assert "effort:low:unsupported" in plan["cases"][0]["missing_requirements"]


def test_default_profile_requires_every_selected_capability_and_three_efforts() -> None:
    plan = build_plan(load_cases(ROOT), model="kimi-k31-pro", root=ROOT)
    assert not any(case["missing_requirements"] for case in plan["cases"])
    profile = load_profile("kimi-k31-pro", ROOT)
    assert set(profile["efforts"]) == {"low", "high", "max"}
    assert all(rule["expectation"] == "required" for rule in profile["efforts"].values())


def test_profile_has_one_authoritative_feature_and_effort_contract(tmp_path) -> None:
    import yaml
    (tmp_path / "profiles").mkdir()
    (tmp_path / "schemas").mkdir()
    (tmp_path / "schemas/capability-profile.schema.json").write_text((ROOT / "schemas/capability-profile.schema.json").read_text())
    profile = load_profile("kimi-k31-pro", ROOT)
    profile["capabilities"] = {"reasoning": {"efforts": ["medium"]}}
    (tmp_path / "profiles/kimi-k31-pro.yaml").write_text(yaml.safe_dump(profile))
    with pytest.raises(ConfigError, match="Additional properties"):
        load_profile("kimi-k31-pro", tmp_path)


def test_negative_probes_do_not_infer_success_requirements() -> None:
    case = next(case for case in load_cases(ROOT) if case["id"] == "工程验收30-05")
    plan = build_plan([case], model="kimi-k31-pro", root=ROOT)
    assert plan["cases"][0]["required_features"] == ["structured_output"]
    assert plan["request_budget"] == 1


def test_fixture_is_scanned_not_whitelisted_wholesale(tmp_path) -> None:
    relative = "eval/fixtures/conversation_state/case-a-invalid-arguments.jsonl"
    path = tmp_path / relative
    path.parent.mkdir(parents=True)
    value = json.loads((ROOT / relative).read_text())
    path.write_text(json.dumps(value))
    assert read_request({"request_fixture": relative}, tmp_path)["messages"]
    value["messages"].append({"role": "user", "content": "Bearer synthetic-fixture-key-material"})
    path.write_text(json.dumps(value))
    with pytest.raises(ConfigError, match="credential material"):
        read_request({"request_fixture": relative}, tmp_path)
