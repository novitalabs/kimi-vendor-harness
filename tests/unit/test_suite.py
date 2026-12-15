"""The official-suite layer must invoke a pinned checkout without touching its numbers."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from novita_self_test.config import ConfigError, ServiceAccess
from novita_self_test.contracts import validate_contract
from novita_self_test.suite import (OFFICIAL_SUITES, build_command, check_checkout,
                                    checkout_revision, load_suite, parse_counts,
                                    run_suite, suite_rows, unfetched_lfs)


def service(**overrides) -> ServiceAccess:
    raw = {"model_family": "kimi-k31-pro", "base_url": "http://127.0.0.1:9/v1", "served_model": "kimi-k3.1-pro",
           "api_key_env": "KIMI_API_KEY", "headers": {}, "think_mode": "kimi"}
    raw.update(overrides)
    return ServiceAccess.from_dict(raw)


def checkout(tmp_path: Path, target: str) -> Path:
    (tmp_path / target).mkdir(parents=True)
    return tmp_path


@pytest.fixture
def pinned_params(monkeypatch):
    """A verified 19-node fixture, so tests of result handling reach the mocked subprocess."""
    from novita_self_test import suite
    from novita_self_test.kvv_policy import policy
    from novita_self_test.model_contract import load_profile

    manifest = policy(load_profile("kimi-k31-pro"), "regression")
    collection = manifest["collections"]["params"]
    monkeypatch.setattr(suite, "checkout_revision", lambda _: PIN)
    monkeypatch.setattr(suite, "checkout_clean", lambda _: True)
    monkeypatch.setattr(suite, "inputs", lambda _: {k: manifest[k] for k in ("dataset_sha256", "lock_sha256")})
    monkeypatch.setattr(suite, "collect_breakdown", lambda *a: {
        "collected": 19, "endpoint": 19, "offline": 0, "node_sha256": collection["sha256"]})
    monkeypatch.setattr(suite, "observations", lambda _: {
        "statuses": {"200": 17, "400": 14}, "service_faults": 0, "parameters": suite.parameter_matrix(), "versions": {"pytest": "test"}, "observed": True})
    monkeypatch.setenv("KIMI_API_KEY", "fixture-only")


def test_catalog_exposes_four_sheet_rows_and_supplemental_suite():
    names = {row["suite"] for row in suite_rows()}
    assert names == {"k3-features", "prompt-tokens", "params", "tool-call-json-schema", "toolcall-reject-cases"}
    assert load_suite("toolcall-reject-cases")["official"] is None
    assert load_suite("k3-features")["official"] == {"passed": 112, "skipped": 8}


def test_unknown_suite_is_a_config_error():
    with pytest.raises(ConfigError) as caught:
        load_suite("walle")
    assert caught.value.code == "official_suite_unknown"


def test_command_carries_no_credential():
    argv = build_command(Path("/tmp/kvv"), load_suite("params"), service(), python="python3")
    joined = " ".join(argv)
    assert "--api-key" not in joined
    assert argv[:4] == ["python3", "-m", "pytest", "tests/params"]
    assert "--base-url" in argv and "http://127.0.0.1:9/v1" in argv
    assert "--smoke-model" in argv and "kimi-k3.1-pro" in argv
    assert "--think-mode" in argv and "kimi" in argv


def test_extra_arguments_are_appended_verbatim():
    argv = build_command(Path("/tmp/kvv"), load_suite("params"), service(), extra=["--max-cases", "5"])
    assert argv[-2:] == ["--max-cases", "5"]


@pytest.mark.parametrize("flags", [["--base-url=https://example.invalid"], ["--smoke-model", "other"],
                                   ["--think-mode=opensource"]])
def test_suite_extras_cannot_substitute_a_different_target(flags):
    with pytest.raises(ConfigError, match="cannot override"):
        build_command(Path("/tmp/kvv"), load_suite("params"), service(), extra=flags)


@pytest.mark.parametrize("output,expected", [
    ("tests/params/test_x.py::test_y PASSED [ 50%]\n19 passed in 41.20s\n",
     {"passed": 19}),
    ("112 passed, 8 skipped, 3 warnings in 812.55s (0:13:32)", {"passed": 112, "skipped": 8}),
    ("2 failed, 73 passed, 1 error in 12.00s", {"failed": 2, "passed": 73, "error": 1}),
    ("490 passed, 2 xfailed in 900.00s", {"passed": 490, "xfailed": 2}),
])
def test_parse_counts_reads_the_summary_line(output, expected):
    assert parse_counts(output) == expected


def test_parse_counts_ignores_per_test_lines():
    output = "\n".join(f"tests/x.py::test_{n} PASSED [ 10%]" for n in range(40))
    with pytest.raises(ConfigError) as caught:
        parse_counts(output)
    assert caught.value.code == "official_suite_output_unparsable"


def test_parse_counts_prefers_the_last_summary():
    output = "5 failed in 1.00s\n--- rerun ---\n19 passed in 2.00s\n"
    assert parse_counts(output) == {"passed": 19}


def test_checkout_must_contain_the_suite_target(tmp_path):
    (tmp_path / "tests").mkdir()
    with pytest.raises(ConfigError) as caught:
        check_checkout(tmp_path, load_suite("params"))
    assert caught.value.code == "official_suite_checkout_invalid"


def test_without_execute_nothing_runs_and_the_report_is_blocked(tmp_path):
    root = checkout(tmp_path, "tests/params")
    report = run_suite("params", checkout=root, service=service(), execute=False)
    assert report["status"] == "blocked"
    assert report["executed"] is False
    assert report["endpoint_requests"] is None
    assert report["counts"] is None
    assert report["problems"][0]["code"] == "official_suite_authorization_required"


def test_execute_sets_the_key_in_the_environment_only(tmp_path, monkeypatch, pinned_params):
    """The key must never reach argv: pytest writes its command line to ps."""
    root = checkout(tmp_path, "tests/params")
    seen: dict[str, object] = {}

    class Completed:
        returncode = 0
        stdout = b"19 passed in 3.00s\n"
        stderr = b""

    def fake_run(command, **kwargs):
        seen["command"] = command
        seen["env"] = kwargs["env"]
        return Completed()

    monkeypatch.setenv("KIMI_API_KEY", "sk-live-secret-value-1234")
    monkeypatch.setattr("novita_self_test.suite._git", lambda *a, **k: type("C", (), {"returncode": 1, "stdout": b""})())
    monkeypatch.setattr("novita_self_test.suite.subprocess.run", fake_run)
    report = run_suite("params", checkout=root, service=service(), execute=True)
    assert "sk-live-secret-value-1234" not in " ".join(seen["command"])
    assert seen["env"]["KIMI_API_KEY"] == "sk-live-secret-value-1234"
    assert report["status"] == "passed"  # Verified regression population only.
    assert report["match"] is True
    assert report["counts"] == {"passed": 19}


def test_missing_counts_fail_the_run(tmp_path, monkeypatch, pinned_params):
    root = checkout(tmp_path, "tests/params")
    monkeypatch.setattr("novita_self_test.suite.subprocess.run",
                        lambda command, **kwargs: type("C", (), {"returncode": 5, "stdout": b"no tests ran in 0.01s\n", "stderr": b""})())
    report = run_suite("params", checkout=root, service=service(), execute=True)
    assert report["status"] == "failed"
    assert report["problems"][0]["code"] == "official_suite_output_unparsable"


def test_a_different_count_is_reported_not_rounded(tmp_path, monkeypatch, pinned_params):
    root = checkout(tmp_path, "tests/params")
    monkeypatch.setattr("novita_self_test.suite.subprocess.run",
                        lambda command, **kwargs: type("C", (), {"returncode": 1, "stdout": b"1 failed, 18 passed in 3.00s\n", "stderr": b""})())
    report = run_suite("params", checkout=root, service=service(), execute=True)
    codes = [problem["code"] for problem in report["problems"]]
    assert report["status"] == "failed"
    assert "official_suite_failed" in codes
    assert "official_suite_count_mismatch" in codes
    assert report["match"] is False


def test_timeout_is_a_failure_not_a_crash(tmp_path, monkeypatch, pinned_params):
    root = checkout(tmp_path, "tests/params")

    def run(command, **kwargs):
        raise subprocess.TimeoutExpired(command, kwargs.get("timeout"))

    monkeypatch.setattr("novita_self_test.suite.subprocess.run", run)
    report = run_suite("params", checkout=root, service=service(), execute=True, timeout=1.0)
    assert report["status"] == "failed"
    assert report["problems"][0]["code"] == "official_suite_timeout"


def test_report_serializes_without_the_key(tmp_path, monkeypatch, pinned_params):
    root = checkout(tmp_path, "tests/params")
    monkeypatch.setenv("KIMI_API_KEY", "sk-live-secret-value-1234")
    monkeypatch.setattr("novita_self_test.suite.subprocess.run",
                        lambda command, **kwargs: type("C", (), {"returncode": 0, "stdout": b"19 passed in 1.00s\n", "stderr": b"connecting with sk-live-secret-value-1234"})())
    report = run_suite("params", checkout=root, service=service(), execute=True)
    assert "sk-live-secret-value-1234" not in json.dumps(report)


def test_an_unfetched_lfs_checkout_is_refused_before_it_runs(tmp_path, monkeypatch):
    """A pointer file measures the checkout, not the deployment."""
    root = checkout(tmp_path, "tests/params")
    cases = root / "testdata/prompt_token_cases"
    cases.mkdir(parents=True)
    (cases / "cases.jsonl").write_text(
        "version https://git-lfs.github.com/spec/v1\n"
        "oid sha256:16476e10cdb6d9a0526028558e36876f32a031624edc96185282c8e193511cc3\n"
        "size 39353\n", encoding="utf-8")
    assert unfetched_lfs(root) == ["testdata/prompt_token_cases/cases.jsonl"]

    def must_not_run(*args, **kwargs):
        raise AssertionError("an unfetched checkout must not reach pytest")

    monkeypatch.setattr("novita_self_test.suite._git", lambda *a, **k: type("C", (), {"returncode": 1, "stdout": b""})())
    monkeypatch.setattr("novita_self_test.suite.subprocess.run", must_not_run)
    report = run_suite("params", checkout=root, service=service(), execute=True)
    assert report["status"] == "failed"
    assert report["problems"][0]["code"] == "official_suite_lfs_unfetched"
    assert report["unfetched_lfs"] == ["testdata/prompt_token_cases/cases.jsonl"]


def test_real_content_is_not_mistaken_for_a_pointer(tmp_path):
    root = checkout(tmp_path, "tests/params")
    cases = root / "testdata/prompt_token_cases"
    cases.mkdir(parents=True)
    (cases / "cases.jsonl").write_text('{"id": "x", "expected_prompt_tokens": 99}\n', encoding="utf-8")
    assert unfetched_lfs(root) == []


def test_each_suite_carries_its_own_documented_flags():
    """The flags change what the suite measures; they are not a convenience."""
    argv = build_command(Path("/x"), load_suite("tool-call-json-schema"), service(), python="py")
    assert "--thinking" in argv, "without --thinking the suite sends thinking:disabled"
    assert argv[argv.index("--reruns") + 1] == "3"
    assert "4" in argv and "-n" in argv

    params = build_command(Path("/x"), load_suite("params"), service(), python="py")
    assert "--thinking" not in params


def test_caller_extras_come_last_so_they_can_override():
    argv = build_command(Path("/x"), load_suite("params"), service(),
                         python="py", extra=["--max-cases", "1"])
    assert argv[-2:] == ["--max-cases", "1"]


def test_a_non_git_checkout_reports_no_revision(tmp_path):
    """Unknown stays None; a guessed revision would make a count unfalsifiable."""
    root = checkout(tmp_path, "tests/params")
    assert checkout_revision(root) is None


def test_a_checkout_that_collects_other_counts_is_not_comparable(tmp_path, monkeypatch, pinned_params):
    """The sheet's totals were taken on the vendor's tree, not on this checkout.

    Saying "not comparable" is different from claiming a mismatch: three of the
    four suites collect a different number of tests than the sheet reports, so a
    plain equality test would be false forever and stop carrying information.
    """
    root = checkout(tmp_path, "tests/params")
    monkeypatch.setattr("novita_self_test.suite._git",
                        lambda *a, **k: type("C", (), {"returncode": 1, "stdout": b""})())
    monkeypatch.setattr("novita_self_test.suite.subprocess.run",
                        lambda command, **kwargs: type("C", (), {
                            "returncode": 0, "stdout": b"25 passed in 3.00s\n", "stderr": b""})())
    report = run_suite("params", checkout=root, service=service(), execute=True)
    assert report["collected"] == 25
    assert report["comparable"] is False
    assert report["match"] is None
    assert "official_suite_not_comparable" in [p["code"] for p in report["problems"]]


def test_equal_totals_are_compared_key_by_key(tmp_path, monkeypatch, pinned_params):
    root = checkout(tmp_path, "tests/params")
    monkeypatch.setattr("novita_self_test.suite._git",
                        lambda *a, **k: type("C", (), {"returncode": 1, "stdout": b""})())
    monkeypatch.setattr("novita_self_test.suite.subprocess.run",
                        lambda command, **kwargs: type("C", (), {
                            "returncode": 0, "stdout": b"17 passed, 2 failed in 3.00s\n", "stderr": b""})())
    report = run_suite("params", checkout=root, service=service(), execute=True)
    assert report["collected"] == 19 and report["comparable"] is True
    assert report["match"] is False
    codes = [p["code"] for p in report["problems"]]
    assert "official_suite_count_mismatch" in codes
    assert "official_suite_not_comparable" not in codes


def test_the_catalog_command_satisfies_its_contract(capsys):
    """A catalog key the schema does not allow must fail here, not at the caller."""
    from novita_self_test.cli import main

    assert main(["suite", "list"]) == 0
    rendered = json.loads(capsys.readouterr().out)
    assert rendered["kind"] == "official_suite_catalog"
    assert rendered["status"] == "ready"
    assert rendered["endpoint_requests"] == 0
    assert {row["suite"] for row in rendered["suites"]} == set(OFFICIAL_SUITES)
    for row in rendered["suites"]:
        assert row["args"] == OFFICIAL_SUITES[row["suite"]]["args"]


@pytest.mark.parametrize("setup,expect", [
    ("guard", "official_suite_authorization_required"),
    ("lfs", "official_suite_lfs_unfetched"),
])
def test_every_early_return_satisfies_the_report_contract(tmp_path, monkeypatch, setup, expect):
    """A guard path that skips contract validation is a chain defect of its own."""
    root = checkout(tmp_path, "tests/params")
    monkeypatch.setattr("novita_self_test.suite._git",
                        lambda *a, **k: type("C", (), {"returncode": 1, "stdout": b""})())
    if setup == "lfs":
        cases = root / "testdata/prompt_token_cases"
        cases.mkdir(parents=True)
        (cases / "cases.jsonl").write_text(
            "version https://git-lfs.github.com/spec/v1\noid sha256:00\nsize 1\n", encoding="utf-8")
    report = run_suite("params", checkout=root, service=service(), execute=False)
    validate_contract(report, "official-suite.schema.json")
    assert report["problems"][0]["code"] == expect
    assert report["collected"] is None and report["comparable"] is None


def test_suite_backed_rows_agree_with_the_pinned_official_numbers():
    """The sheet's counts live in two places; drift between them is a real bug.

    `OFFICIAL_SUITES` holds the numbers the report compares against, while each
    accuracy row keeps the sheet's own wording in `official_result`. Both are
    transcriptions of the same cell, so they are checked against each other
    rather than trusted separately.
    """
    import re

    from novita_self_test.requirements import load_documents

    rows = [(item["id"], item["method"], item["official_result"])
            for document in load_documents("kimi-k31-pro")
            for item in document["items"]
            if (item.get("method") or "").startswith("KVV:")]

    assert rows, "no suite-backed accuracy rows found"
    for item_id, method, official_result in rows:
        suite = method[len("KVV:"):]
        assert suite in OFFICIAL_SUITES, f"{item_id} names an unknown suite {suite}"
        parsed = {"passed": int(m.group(1))} if (m := re.search(r"(\d+)\s*Pass", official_result)) else {}
        if m := re.search(r"(\d+)\s*skipped", official_result):
            parsed["skipped"] = int(m.group(1))
        else:
            parsed.setdefault("skipped", 0)
        assert parsed == OFFICIAL_SUITES[suite]["official"], (
            f"{item_id}: registry says {official_result!r} -> {parsed}, "
            f"suite layer says {OFFICIAL_SUITES[suite]['official']}")


def _item(**overrides):
    item = {"id": "ACC-1.9", "group": "precision", "mandatory": True,
            "entry": "external", "coverage": "gap", "witnesses": [],
            "method": "KVV:prompt-tokens", "gap_reason": "external suite owns it"}
    item.update(overrides)
    return item


def _report(**overrides):
    base = {"suite": "prompt-tokens", "status": "failed", "executed": True, "mode": "official",
            "revision": "28399351e2", "counts": {"passed": 149, "failed": 71},
            "official": {"passed": 75, "skipped": 0}, "comparability": True,
            "collected": 220, "comparable": False, "match": None,
            "problems": [{"code": "official_suite_failed"}, {"code": "official_suite_not_comparable"}]}
    base.update(overrides)
    return base


def test_a_suite_backed_row_relays_the_suite_failure():
    from novita_self_test.item_rollup import item_verdict

    verdict = item_verdict(_item(), {}, set(), {"prompt-tokens": _report()})
    assert verdict["verdict"] == "failed"
    assert verdict["suite"]["counts"] == {"passed": 149, "failed": 71}
    assert verdict["suite"]["revision"] == "28399351e2"


def test_a_comparable_pass_requires_confirmed_provenance():
    from novita_self_test.item_rollup import item_verdict

    report = _report(status="passed", problems=[], comparable=True, match=True,
                     counts={"passed": 75}, collected=75, exit_code=0)
    assert item_verdict(_item(), {}, set(), {"prompt-tokens": report})["verdict"] == "blocked"
    report.update(revision=PIN, baseline="certification", baseline_state="confirmed",
                  provenance={"verified": True, "expected_revision": PIN})
    assert item_verdict(_item(), {}, set(), {"prompt-tokens": report})["verdict"] == "passed"


@pytest.mark.parametrize("change", [
    {"status": "failed"}, {"exit_code": 1}, {"comparable": False}, {"match": None},
    {"problems": [{"code": "unknown_problem"}]},
])
def test_an_inconsistent_suite_result_cannot_certify_a_row(change):
    from novita_self_test.item_rollup import item_verdict

    report = _report(status="passed", problems=[], comparable=True, match=True,
                     counts={"passed": 75}, collected=75, exit_code=0)
    report.update(revision=PIN, baseline="certification", baseline_state="confirmed",
                  provenance={"verified": True, "expected_revision": PIN})
    report.update(change)
    assert item_verdict(_item(), {}, set(), {"prompt-tokens": report})["verdict"] == "blocked"


@pytest.mark.parametrize("outcome,verdict", [
    ("timeout", "blocked"),
    ("unparsable", "blocked"),
    ("lfs", "not_run"),
    ("count_mismatch", "failed"),
    ("endpoint_only", "partial"),
    ("official", "partial"),
])
def test_saved_suite_relay_requires_a_successful_official_run(tmp_path, monkeypatch, pinned_params, outcome, verdict):
    from novita_self_test.item_rollup import item_verdict
    from novita_self_test.suite import load_suite_report

    root = checkout(tmp_path, "tests/params")
    if outcome == "lfs":
        (root / "testdata").mkdir()
        (root / "testdata/cases").write_text("version https://git-lfs.github.com/spec/v1\n")

    def fake_pytest(command, **kwargs):
        if outcome == "timeout":
            raise subprocess.TimeoutExpired(command, 1)
        summary = {"unparsable": b"no tests ran", "count_mismatch": b"18 passed, 1 skipped"}.get(
            outcome, b"19 passed")
        return subprocess.CompletedProcess(command, 0, summary + b" in 0.1s\n", b"")

    monkeypatch.setattr("novita_self_test.suite.checkout_revision", lambda root: PIN)
    monkeypatch.setattr("novita_self_test.suite.checkout_clean", lambda root: True)
    monkeypatch.setattr("novita_self_test.suite.subprocess.run", fake_pytest)
    report = run_suite("params", checkout=root, service=service(), execute=True,
                       endpoint_only=outcome == "endpoint_only")
    path = tmp_path / "suite.json"
    path.write_text(json.dumps(report))
    row = item_verdict(_item(method="KVV:params"), {}, set(), {"params": load_suite_report(path)})
    assert row["verdict"] == verdict
    assert row["suite"]["status"] == report["status"]
    if outcome == "lfs":
        assert report["executed"] is False


def test_a_run_without_comparable_counts_is_partial_not_passed():
    from novita_self_test.item_rollup import item_verdict

    report = _report(status="failed", problems=[{"code": "official_suite_not_comparable"}])
    assert item_verdict(_item(), {}, set(), {"prompt-tokens": report})["verdict"] == "partial"


def test_a_resolved_but_unexecuted_suite_is_not_run():
    from novita_self_test.item_rollup import item_verdict

    report = _report(executed=False, status="blocked",
                     problems=[{"code": "official_suite_authorization_required"}])
    assert item_verdict(_item(), {}, set(), {"prompt-tokens": report})["verdict"] == "not_run"


def test_without_a_suite_report_the_row_stays_external():
    from novita_self_test.item_rollup import item_verdict

    assert item_verdict(_item(), {}, set())["verdict"] == "external"
    assert item_verdict(_item(), {}, set(), {"k3-features": _report()})["verdict"] == "external"


def test_a_handwritten_report_cannot_be_relayed(tmp_path):
    """The relay must not become a way to assert a verdict by writing a file."""
    payload = tmp_path / "fake.json"
    payload.write_text(json.dumps({"kind": "endpoint_report", "suite": "prompt-tokens"}), encoding="utf-8")
    from novita_self_test.suite import load_suite_report

    with pytest.raises(ConfigError) as caught:
        load_suite_report(payload)
    assert caught.value.code == "official_suite_report_invalid"


PIN = "28399351e21dfb5ed94d509c7fb1874b1fea7d20"


@pytest.mark.parametrize("revision,clean,args,expected", [
    (PIN, True, [], "passed"),
    (PIN, True, ["--color=no"], "passed"),
    (None, True, [], "blocked"),
    ("f" * 40, True, [], "blocked"),
    (PIN, False, [], "blocked"),
    (PIN, None, [], "blocked"),
    (PIN, True, ["-k", "only_a_subset"], "incomplete"),
])
def test_count_alone_cannot_confirm_official_run(tmp_path, monkeypatch, pinned_params, revision, clean, args, expected):
    from novita_self_test.item_rollup import item_verdict

    root = checkout(tmp_path, "tests/params")
    monkeypatch.setattr("novita_self_test.suite.checkout_revision", lambda _: revision)
    monkeypatch.setattr("novita_self_test.suite.checkout_clean", lambda _: clean)
    monkeypatch.setattr("novita_self_test.suite.subprocess.run",
                        lambda command, **kw: subprocess.CompletedProcess(command, 0, b"19 passed in 1s", b""))
    r = run_suite("params", checkout=root, service=service(), execute=True, extra=args)
    assert r["status"] == expected
    if expected == "blocked":
        assert not r["executed"] and r["counts"] is None
        return
    assert r["match"] is True
    assert r["provenance"]["verified"] is (expected == "passed")
    row = item_verdict(_item(method="KVV:params"), {}, set(), {"params": r})
    assert row["verdict"] == "partial"  # The regression baseline cannot certify a sheet row.
    validate_contract(r, "official-suite.schema.json")


def test_imported_suite_must_match_its_command_and_authority(monkeypatch, tmp_path):
    from novita_self_test.suite import verify_suite_binding
    from novita_self_test.model_contract import load_profile
    from novita_self_test.config import workspace_root
    root = checkout(tmp_path, "tests/params")
    monkeypatch.setattr("novita_self_test.suite.checkout_revision", lambda _: PIN)
    monkeypatch.setattr("novita_self_test.suite.checkout_clean", lambda _: True)
    r = run_suite("params", checkout=root, service=service())
    profile = load_profile(service().model_family)
    verify_suite_binding(r, service(), profile, workspace_root())
    for change in ({"revision": "f"*40}, {"command": r["command"] + ["-k", "subset"]},
                   {"official": {"passed": 2}}):
        with pytest.raises(ConfigError, match="provenance"):
            verify_suite_binding({**r, **change}, service(), profile, workspace_root())


def test_suite_cannot_certify_headers_it_does_not_forward(tmp_path, monkeypatch):
    monkeypatch.setattr("novita_self_test.suite.checkout_revision", lambda _: PIN)
    monkeypatch.setattr("novita_self_test.suite.checkout_clean", lambda _: True)
    report = run_suite("params", checkout=checkout(tmp_path, "tests/params"),
                       service=service(headers={"x-route": "custom"}))
    assert not report["provenance"]["target_verified"]
    assert not report["provenance"]["verified"]
    with pytest.raises(ConfigError) as exc:
        build_command(tmp_path, load_suite("params"), service(), extra=["--api-key"])
    assert exc.value.code == "credential_material_forbidden"

def test_candidate_reproduces_counts_without_certification():
    rows = {r["suite"]: r for r in suite_rows(baseline="certification")}
    assert {r["state"] for r in rows.values()} == {"candidate"}
    assert {r["commit"] for r in rows.values()} == {"cbea4c25fcaab42dc7acec65a54e89f831be481d"}
    assert sum(r["collection"]["nodes"] for r in rows.values()) == 707
    assert sum(r["collection"]["nodes"] for r in suite_rows()) == 912
    for row in rows.values():
        if row["official"]:
            assert row["collection"]["nodes"] == sum(row["official"].values())


def test_native_thinking_is_a_subset_not_a_new_sheet_score(tmp_path):
    path = tmp_path / "tests/k3_features/test_thinking_effort.py"
    path.parent.mkdir(parents=True)
    path.touch()
    r = run_suite("k3-features", service=service(), checkout=tmp_path, focus="thinking")
    assert r["command"][3] == "tests/k3_features/test_thinking_effort.py"
    assert r["collection"]["nodes"] == 16 and r["collection"]["skipped"] == 4
    assert r["official"] is None and r["match"] is None and not r["executed"]
    validate_contract(r, "official-suite.schema.json")
    with pytest.raises(ConfigError):
        run_suite("params", service=service(), checkout=tmp_path, focus="thinking")


def test_suite_env_is_fixed_and_no_inherited_credential(tmp_path, monkeypatch):
    from novita_self_test.kvv_policy import child_environment
    for key in ("KVV_TOKEN_PARAM", "WALLE_CASE_DIR", "WALLE_SELECTION", "WALLE_MAX_TOKENS",
                "ENABLE_THINKING_EFFORT", "PYTEST_ADDOPTS", "KIMI_API_KEY", "TOOL_JSON_REPORT"):
        monkeypatch.setenv(key, "invalid")
    actual = child_environment(tmp_path, tmp_path.parent)
    assert actual["WALLE_MAX_TOKENS"] == "2048"
    assert actual["WALLE_CASE_DIR"] == str(tmp_path / "testdata/walle_validator_cases/validator_cases")
    assert actual["ENABLE_THINKING_EFFORT"] == "true" and actual["WALLE_SELECTION"] == "all"
    assert actual["KVV_TOKEN_PARAM"] == "max_tokens"
    assert "PYTEST_ADDOPTS" not in actual and "KIMI_API_KEY" not in actual
    assert Path(actual["TOOL_JSON_REPORT"]).parent == tmp_path.parent


def test_node_substitution_before_launch_blocks_pytest_execution(tmp_path, monkeypatch, pinned_params):
    root = checkout(tmp_path, "tests/params")
    monkeypatch.setattr("novita_self_test.suite.collect_breakdown",
                        lambda *a: {"collected": 19, "offline": 0, "endpoint": 19, "node_sha256": "0"*64})
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: pytest.fail("unexpected launch"))
    r = run_suite("params", checkout=root, service=service(), execute=True)
    assert not r["executed"] and r["status"] == "blocked"


def test_native_counts_survive_transport_failure(tmp_path, monkeypatch, pinned_params):
    from novita_self_test.item_rollup import item_verdict
    monkeypatch.setattr("novita_self_test.suite.observations", lambda _: {
        "statuses": {"500": 1}, "service_faults": 1, "versions": {"pytest": "test"}, "observed": True})
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: subprocess.CompletedProcess(a, 0, b"19 passed in 2s", b""))
    r = run_suite("params", checkout=checkout(tmp_path, "tests/params"), service=service(), execute=True)
    assert r["match"] and r["pytest_status"] == "passed" and r["status"] == "incomplete"
    assert item_verdict(_item(method="KVV:params"), {}, set(), {"params": r})["verdict"] == "blocked"
    validate_contract(r, "official-suite.schema.json")


def test_two_k3_recipes_have_separate_identity(tmp_path):
    path = checkout(tmp_path, "tests/k3_features")
    serial = run_suite("k3-features", checkout=path, service=service())
    parallel = run_suite("k3-features", checkout=path, service=service(), k3_workers=5)
    assert "-n" not in serial["command"]
    assert parallel["command"][-4:] == ["-n", "5", "-ra", "-v"]
    assert serial["provenance"]["invocation_sha256"] != parallel["provenance"]["invocation_sha256"]
    with pytest.raises(ConfigError):
        run_suite("k3-features", checkout=path, service=service(), k3_workers=5, focus="thinking")


def test_full_parameter_matrix_and_strict_rejections(tmp_path, monkeypatch, pinned_params):
    from novita_self_test import suite
    matrix = suite.parameter_matrix()
    assert len(matrix) == 31 and matrix.count(["disabled.temperature=0.6", 200]) == 3
    assert ["enabled.temperature=0", 200] in matrix and ["enabled.temperature=0.6", 200] in matrix
    assert ["tool_name_length=128", 200] in matrix
    for mode in ("enabled", "disabled"):
        for label in ("temperature=-0.1", "temperature=2", "temperature=1.1",
                      "top_p=0.8", "n=2", "frequency_penalty=0.5", "presence_penalty=0.5"):
            assert [mode + "." + label, 400] in matrix
    matrix[matrix.index(["enabled.n=2", 400])][1] = 422
    monkeypatch.setattr(suite, "observations", lambda _: {
        "statuses": {"200": 17, "400": 13, "422": 1}, "parameters": matrix, "observed": True,
        "service_faults": 0, "versions": {"pytest": "test"}})
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: subprocess.CompletedProcess(a, 0, b"19 passed in 1s", b""))
    r = run_suite("params", checkout=checkout(tmp_path, "tests/params"), service=service(), execute=True)
    assert r["match"] and r["pytest_status"] == "passed" and r["status"] == "incomplete"
    assert [p["code"] for p in r["problems"]] == ["official_suite_params_incomplete"]


def test_relay_rechecks_population_parameters_and_status_counts(tmp_path, monkeypatch, pinned_params):
    from copy import deepcopy
    from novita_self_test import suite
    from novita_self_test.config import workspace_root
    profile = suite.load_profile("kimi-k31-pro")
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: subprocess.CompletedProcess(a, 0, b"19 passed in 1s", b""))
    r = run_suite("params", checkout=checkout(tmp_path, "tests/params"), service=service(), execute=True)
    suite.verify_suite_binding(r, service(), profile, workspace_root())
    for field, key, new in [("environment", "WALLE_MAX_TOKENS", "128"),
                            ("inputs", "lock_sha256", "0"*64),
                            ("collection", "nodes", 18),
                            ("breakdown", "node_sha256", "0"*64),
                            ("http", "service_faults", 1),
                            ("http", "parameters", []),
                            ("http", "statuses", {"200": 31}),
                            ("counts", "passed", 20)]:
        changed = deepcopy(r)
        changed[field][key] = new
        with pytest.raises(ConfigError) as caught:
            suite.verify_suite_binding(changed, service(), profile, workspace_root())
        assert caught.value.code == "official_suite_report_invalid"
