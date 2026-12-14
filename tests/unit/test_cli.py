from __future__ import annotations

import json
from pathlib import Path
import tomllib

import pytest

from novita_self_test import __version__
from novita_self_test.cli import main
from novita_self_test.capability_runtime import CapabilityClient

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def no_endpoint_calls(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("zero-traffic command accessed endpoint")
    monkeypatch.setattr(CapabilityClient, "call", forbidden)


def test_summary_and_json_share_model_applicability(capsys):
    options = ["--model", "kimi-k31-pro", "--select", "工程验收58-01"]
    assert main(["plan", *options, "--format", "summary"]) == 0
    summary = capsys.readouterr().out
    assert main(["plan", *options]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["producer"]["version"] == __version__
    case = plan["cases"][0]
    assert case["missing_requirements"] == []
    assert f"工程验收58-01 | {case['planned_requests']} requests | applicable" in summary
    assert plan["request_budget"] == case["planned_requests"]


def test_plan_defaults_to_smoke_all_is_explicit_and_profile_is_validated(capsys):
    assert main(["plan"]) == 0
    smoke = json.loads(capsys.readouterr().out)
    assert len(smoke["cases"]) == 9
    assert smoke["request_budget"] == 13
    assert main(["plan", "--select", "all"]) == 0
    cases = json.loads(capsys.readouterr().out)["cases"]
    assert len(cases) == 144
    assert any("smoke" not in case["tags"] for case in cases)
    assert all(case["scope"] == "endpoint" for case in cases)
    assert main(["plan", "--model", "missing-profile"]) == 2
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "configuration_invalid"


@pytest.mark.parametrize("format", ["summary", "json"])
def test_plan_out_matches_stdout_and_repeat_budget(tmp_path, capsys, format):
    out = tmp_path / "plan.txt"
    assert main(["plan", "--repeat", "2", "--format", format, "--out", str(out)]) == 0
    text = capsys.readouterr().out
    assert text == out.read_text()
    if format == "json":
        assert json.loads(text)["request_budget"] == 26
    else:
        assert "requests: 26" in text
        assert "No endpoint traffic generated" in text


def test_catalog_refinement_suggestions_and_lint(capsys):
    assert main(["plan", "--select", "role:gate", "--filter", "component:tool_parser", "--format", "catalog"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["kind"] == "case_catalog"
    assert len(result["cases"]) == 19 and result["request_budget"] == 26
    assert all(case["file"] and case["line"] > 0 and "steps" not in case for case in result["cases"])
    assert main(["plan", "--select", "tool_call/choice", "--exclude", "tag:negative", "--format", "catalog"]) == 0
    assert not any("negative" in row["tags"] for row in json.loads(capsys.readouterr().out)["cases"])
    assert main(["plan", "--select", "component:tool_parsr"]) == 2
    problem = json.loads(capsys.readouterr().out)["error"]
    assert "component:tool_parser" in problem["expected"]["suggestions"]
    assert main(["lint", "--file", "eval/constrain/cases.jsonl", "--id", "共享-constrain-01"]) == 0
    lint = json.loads(capsys.readouterr().out)
    located = next(number for number, line in
                    enumerate((ROOT / "eval/constrain/cases.jsonl").read_text().splitlines(), 1)
                    if '"共享-constrain-01"' in line)
    assert lint["kind"] == "case_lint" and lint["cases"][0]["line"] == located
    assert lint["endpoint_requests"] == 0


def test_stream_priority_tags_refine_existing_selectors(capsys):
    assert main(["plan", "--select", "streaming", "--select", "tag:stream-p2", "--filter", "tag:stream",
                 "--exclude", "tag:stream-p1", "--format", "catalog"]) == 0
    catalog = json.loads(capsys.readouterr().out)
    assert catalog["endpoint_requests"] == 0 and catalog["request_budget"] == 9
    assert {case["id"] for case in catalog["cases"]} == {
        "工程验收25-01",
        "共享-assemble-05", "共享-assemble-04", "共享-render-02",
        "共享-usage-03", "共享-assemble-02",
    }
    assert main(["plan", "--select", "tag:stream-p1", "--format", "catalog"]) == 0
    catalog = json.loads(capsys.readouterr().out)
    assert catalog["endpoint_requests"] == 0 and catalog["request_budget"] == 8
    assert len(catalog["cases"]) == 7 and all(case["role"] == "diagnostic" for case in catalog["cases"])
    assert main(["plan", "--select", "tag:stream-p1", "--filter", "tag:opt_in", "--format", "catalog"]) == 0
    catalog = json.loads(capsys.readouterr().out)
    assert catalog["endpoint_requests"] == 0 and catalog["request_budget"] == 1
    assert [case["id"] for case in catalog["cases"]] == ["共享-assemble-01"]


def access_file(tmp_path, **overrides):
    data = {"model_family": "kimi-k31-pro", "base_url": "http://127.0.0.1:1/v1",
            "served_model": "some-custom-deployment", "api_key_env": "CLI_TEST_KEY",
            "headers": {}, "think_mode": "opensource"}
    data.update(overrides)
    path = tmp_path / "access.json"
    path.write_text(json.dumps(data))
    return path


def test_offline_pattern_sample_is_not_selectable(tmp_path, capsys):
    selector = ["--select", "tool_call.schema.unanchored_pattern_values"]
    access = ["--service-access", str(access_file(tmp_path))]
    for command in (["plan", *selector], ["plan", *selector, *access],
                    ["doctor", *selector, *access], ["run", *selector, *access, "--execute"]):
        assert main(command) == 2
        result = json.loads(capsys.readouterr().out)
        assert result["error"]["code"] == "selector_not_found" and result["endpoint_requests"] == 0


def test_tool_schema_path_still_binds_all_eight_requests(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("CLI_TEST_KEY", "synthetic-cli-key")
    path = tmp_path / "plan.json"
    access = ["--service-access", str(access_file(tmp_path))]
    assert main(["plan", "--model", "kimi-k31-pro", "--select", "tool_call/schema", *access,
                 "--max-requests", "8", "--out", str(path)]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["executable"] and plan["opt_in_cases"] == []
    assert len(plan["cases"]) == 4 and len(plan["units"]) == plan["request_budget"] == 8
    assert main(["doctor", "--plan", str(path), *access]) == 0
    doctor = json.loads(capsys.readouterr().out)
    assert doctor["status"] == "passed" and doctor["planned_requests"] == 8 and not doctor["endpoint_probe"]


def test_doctor_validates_access_file_and_key_without_probe(tmp_path, monkeypatch, capsys):
    missing = tmp_path / "missing.json"
    assert main(["doctor", "--service-access", str(missing)]) == 2
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "service_access_invalid"
    path = access_file(tmp_path)
    monkeypatch.delenv("CLI_TEST_KEY", raising=False)
    assert main(["doctor", "--service-access", str(path)]) == 2
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "credential_missing"
    monkeypatch.setenv("CLI_TEST_KEY", "synthetic-cli-key")
    assert main(["doctor", "--service-access", str(path)]) == 0
    output = json.loads(capsys.readouterr().out)
    assert output["access_checked"]
    assert not output["endpoint_probe"]
    assert "synthetic-cli-key" not in json.dumps(output)


def test_doctor_blocks_access_model_mismatch(tmp_path, monkeypatch, capsys):
    path = access_file(tmp_path, model_family="kimi-k3")
    monkeypatch.setenv("CLI_TEST_KEY", "test")
    assert main(["doctor", "--service-access", str(path)]) == 2
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "model_mismatch"


def test_doctor_reports_selected_cases_with_unmet_requirements(tmp_path, monkeypatch, capsys):
    from novita_self_test import cli
    create_plan = cli.create_plan

    def downgraded(**kwargs):
        plan = create_plan(**kwargs)
        plan["cases"] = [{**case, "missing_requirements": ["feature:reasoning:unknown"]} for case in plan["cases"]]
        return plan

    monkeypatch.setattr(cli, "create_plan", downgraded)
    assert main(["doctor", "--select", "工程验收58-01"]) == 2
    output = json.loads(capsys.readouterr().out)
    assert output["status"] == "blocked"
    assert "selected_cases_unsupported" in {problem["code"] for problem in output["problems"]}


@pytest.mark.parametrize("field,value", [("think_mode", "unsupported"), ("api_key_env", None), ("headers", None)])
def test_access_schema_rejects_invalid_or_missing_required_fields(tmp_path, capsys, field, value):
    path = access_file(tmp_path)
    data = json.loads(path.read_text())
    if value is None:
        data.pop(field)
    else:
        data[field] = value
    path.write_text(json.dumps(data))
    assert main(["doctor", "--service-access", str(path)]) == 2
    output = json.loads(capsys.readouterr().out)
    assert output["error"]["code"] == "service_access_invalid"
    assert output["endpoint_requests"] == 0


def test_run_requires_ack_before_access_or_traffic(capsys):
    assert main(["run", "--service-access", "/missing.json"]) == 2
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "execute_ack_required"


def test_smoke_plan_is_endpoint_only_and_budget_is_explicit(capsys):
    assert main(["plan", "--select", "smoke"]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert all(case["scope"] == "endpoint" for case in plan["cases"])
    assert plan["request_budget"] == sum(case["planned_requests"] for case in plan["cases"])
    assert plan["max_output_tokens_budget"] > 0
    assert plan["retries"] == 0
    assert main(["doctor", "--max-requests", "0"]) == 2
    assert "request_budget_exceeds_ceiling" in {p["code"] for p in json.loads(capsys.readouterr().out)["problems"]}


@pytest.mark.parametrize("args", [
    ["list"], ["capabilities", "plan"],
    ["capabilities", "run", "--service-access", "/missing.json", "--execute"],
    ["parser", "run", "--adapter", "no-such-adapter", "--adapter-timeout", "1"],
])
def test_old_commands_and_options_are_rejected_without_traffic(args, capsys):
    assert main(args) == 2
    output = capsys.readouterr()
    assert not output.err
    assert json.loads(output.out)["error"]["code"] == "arguments_invalid"


def test_cli_version_matches_package_and_lock_without_loading_the_catalog(capsys, monkeypatch):
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    lock = tomllib.loads((ROOT / "uv.lock").read_text())
    local = [p for p in lock["package"] if p["name"] == project["name"] and p.get("source") == {"editable": "."}]
    assert [p["version"] for p in local] == [project["version"]] == [__version__]
    monkeypatch.setattr("novita_self_test.cli.contract_catalog", lambda: pytest.fail("version loaded contracts"))
    with pytest.raises(SystemExit) as exit_info:
        main(["--version"])
    assert exit_info.value.code == 0
    captured = capsys.readouterr()
    assert captured.out == f"kimi-harness {__version__}\n" and not captured.err


def test_single_console_entrypoint_and_no_legacy_parser_scripts():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())
    assert project["project"]["scripts"] == {"kimi-harness": "novita_self_test.cli:main"}
    for name in ("run-parser-conformance.py", "validate-parser-conformance.py", "parser_conformance_lib.py"):
        assert not (ROOT / "scripts" / name).exists()


def test_parser_validate_does_not_load_endpoint_catalog(monkeypatch, capsys):
    from novita_self_test import cli
    def forbidden(*args, **kwargs):
        pytest.fail("parser command loaded endpoint plan")
    monkeypatch.setattr(cli, "create_plan", forbidden)
    assert main(["parser", "validate"]) == 0
    output = json.loads(capsys.readouterr().out)
    assert output["vector_count"] == 7
    assert output["trial_count"] == 21
    assert output["kind"] == "parser_validation"


def test_output_budget_applies_to_direct_doctor_and_saved_commands(tmp_path, monkeypatch, capsys):
    from novita_self_test.capability_runtime import CapabilityClient
    monkeypatch.setattr(CapabilityClient, "call", lambda *a, **kw: pytest.fail("HTTP before budget gate"))
    monkeypatch.setenv("CLI_TEST_KEY", "synthetic-local")
    common = ["--service-access", str(access_file(tmp_path, think_mode="kimi")), "--max-requests", "2"]
    path = tmp_path / "plan.json"
    direct = ["--select", "item:工程验收2"]
    saved = ["--plan", str(path)]
    assert main(["plan", *direct, *common, "--max-output-tokens", "131074", "--out", str(path)]) == 0
    capsys.readouterr()
    assert main(["doctor", *saved, *common, "--max-output-tokens", "131073"]) == 0
    assert json.loads(capsys.readouterr().out)["output_budget"]["default_tokens"] == 131072
    for command in (["doctor"], ["run", "--execute"]):
        for form, ceiling, issue in ((direct, 1, "output_budget_exceeded"),
                                     (saved, 131072, "output_budget_exceeded"),
                                     (saved, 131075, "plan_override_invalid")):
            assert main([*command, *form, *common, "--max-output-tokens", str(ceiling)]) == 2
            error = json.loads(capsys.readouterr().out)
            assert error["error"]["code"] == issue and error["endpoint_requests"] == 0
