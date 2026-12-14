"""The offline component loop and the external entry printer."""

from __future__ import annotations

import json
import stat
import sys

import pytest

from novita_self_test.component import BOUNDARIES, describe, run
from novita_self_test.config import ConfigError, ServiceAccess
from novita_self_test.item_entry import render_entry
from novita_self_test.contracts import validate_contract

ROOT = __import__("pathlib").Path(__file__).resolve().parents[2]


def adapter(tmp_path, source: str):
    path = tmp_path / "adapter.py"
    path.write_text(source)
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return f"{sys.executable} {path}"


def test_catalog_lists_every_boundary_with_its_command():
    rows = describe()
    assert {row["boundary"] for row in rows} == set(BOUNDARIES)
    for row in rows:
        assert row["command"].startswith("kimi-harness ")
    # The two legacy boundaries keep their own vector format.
    legacy = {row["boundary"]: row for row in rows if not row["command"].startswith("kimi-harness component")}
    assert set(legacy) == {"parse", "render"}
    assert legacy["parse"]["command"] == "kimi-harness parser run"


def test_validate_without_an_adapter_only_checks_file_shape():
    for boundary, spec in BOUNDARIES.items():
        if spec.get("legacy"):
            continue
        report = run(boundary)
        assert report["kind"] == "component_validation"
        assert report["status"] == "passed" and report["endpoint_requests"] == 0
        assert report["vector_count"] >= 1


def test_a_matching_adapter_passes_and_a_wrong_value_fails(tmp_path):
    # The vector's `request` is the counter input; the usage object is assembled
    # from it, including the totals and detail groups.
    good = adapter(tmp_path, """
import json, sys
for line in sys.stdin:
    if line.strip():
        req = json.loads(line)
        c = req["request"]
        usage = {"prompt_tokens": c["prompt_tokens"], "completion_tokens": c["completion_tokens"],
                 "total_tokens": c["prompt_tokens"] + c["completion_tokens"],
                 "prompt_tokens_details": {"cached_tokens": c["cached_tokens"]},
                 "completion_tokens_details": {"reasoning_tokens": c["reasoning_tokens"]}}
        print(json.dumps({"id": req["id"], "usage": usage}))
""")
    report = run("usage", adapter=good)
    validate_contract(report, "component-report.schema.json")
    assert report["status"] == "passed"

    bad = adapter(tmp_path, """
import json, sys
for line in sys.stdin:
    if line.strip():
        req = json.loads(line)
        c = req["request"]
        usage = {"prompt_tokens": 999, "completion_tokens": c["completion_tokens"],
                 "total_tokens": c["prompt_tokens"] + c["completion_tokens"],
                 "prompt_tokens_details": {"cached_tokens": c["cached_tokens"]},
                 "completion_tokens_details": {"reasoning_tokens": c["reasoning_tokens"]}}
        print(json.dumps({"id": req["id"], "usage": usage}))
""")
    report = run("usage", adapter=bad)
    assert report["status"] == "failed"
    codes = {problem["code"] for row in report["results"] for problem in row["problems"]}
    assert codes == {"component_value_mismatch"}


def test_a_wrong_id_echo_is_rejected(tmp_path):
    wrong = adapter(tmp_path, """
import json, sys
for line in sys.stdin:
    if line.strip():
        req = json.loads(line)
        print(json.dumps({"id": "not-the-input-id", "usage": {}}))
""")
    report = run("usage", adapter=wrong)
    assert report["status"] == "failed"
    codes = {problem["code"] for row in report["results"] for problem in row["problems"]}
    assert codes == {"adapter_result_invalid"}


def test_thinking_adapter_checks_precedence_and_keep_field_presence(tmp_path):
    script = """
import json, sys
fault = sys.argv[1]
for line in sys.stdin:
    v = json.loads(line)
    assert set(v) == {"id", "request"}
    req = v["request"]
    t = req.get("thinking", {})
    enabled = t.get("type", "enabled") == "enabled"
    effort = t.get("effort", req.get("reasoning_effort", "max"))
    if fault == "outer":
        effort = req.get("reasoning_effort", effort)
    controls = {"enabled": enabled, "effort": effort if enabled else None}
    if enabled and t.get("keep") != "interleaved":
        if fault != "missing" or "thinking" in req:
            controls["keep"] = "all"
    elif fault == "null" and enabled:
        controls["keep"] = None
    print(json.dumps({"id": v["id"], "channel": "think" if enabled else "response", "controls": controls}))
"""
    command = adapter(tmp_path, script)
    good = run("thinking", adapter=f"{command} ok")
    validate_contract(good, "component-report.schema.json")
    assert good["status"] == "passed" and good["endpoint_requests"] == 0
    for fault, ids in [("missing", {"thinking.defaults"}), ("null", {"thinking.history_interleaved"}),
                       ("outer", {"thinking.inner_low_over_high", "thinking.inner_high_over_low",
                                  "thinking.inner_max_over_low", "thinking.inner_low_over_none"})]:
        report = run("thinking", adapter=f"{command} {fault}")
        assert report["status"] == "failed"
        assert {r["id"] for r in report["results"] if r["status"] == "failed"} == ids


def test_a_missing_result_line_is_a_count_mismatch(tmp_path):
    silent = adapter(tmp_path, "import sys\nfor _ in sys.stdin: pass\n")
    report = run("usage", adapter=silent)
    assert report["status"] == "failed"
    assert "adapter_result_count_mismatch" in {problem["code"] for problem in report["problems"]}


def test_legacy_boundaries_point_at_their_own_command():
    with pytest.raises(ConfigError) as exc:
        run("parse")
    assert exc.value.code == "component_legacy_boundary"
    assert "kimi-harness parser run" in str(exc.value)


def test_a_boundary_without_goldens_requires_vectors():
    with pytest.raises(ConfigError) as exc:
        run("render")
    # render is a legacy boundary, so it reports that rather than pretending to run.
    assert exc.value.code == "component_legacy_boundary"


def test_unknown_boundary_names_the_valid_ones():
    with pytest.raises(ConfigError) as exc:
        run("no_such_boundary")
    assert exc.value.code == "component_boundary_unknown"
    assert set(exc.value.expected) == set(BOUNDARIES)


def test_vectors_with_a_missing_expect_field_are_blocked(tmp_path):
    path = tmp_path / "vectors.jsonl"
    path.write_text(json.dumps({"id": "x", "request": {}, "expect": {}}) + "\n")
    report = run("usage", vectors=path)
    assert report["status"] == "blocked"
    assert report["problems"][0]["code"] == "component_vectors_invalid"


def access(**overrides):
    value = {"model_family": "kimi-k31-pro", "base_url": "https://kimi.example/v1",
             "served_model": "kimi-k31-pro", "api_key_env": "ENTRY_TEST_KEY", "headers": {},
             "think_mode": "opensource"}
    value.update(overrides)
    return ServiceAccess.from_dict(value)


def test_entry_prints_a_command_without_the_credential():
    output, text = render_entry("kimi-k31-pro", ["item:精度验收-toolcall_thinking_effort-max"], access(), root=ROOT)
    validate_contract(output, "item-entry.schema.json")
    assert output["executed"] is False and output["scored"] is False
    assert output["endpoint_requests"] == 0
    assert "ENTRY_TEST_KEY" in output["env"]["KIMI_VENDOR_API_KEY"]
    rendered = json.dumps(output) + text
    assert "accuracy-launch.sh" in rendered
    if secret := __import__("os").environ.get("ENTRY_TEST_KEY"):
        assert secret not in rendered


def test_entry_without_service_access_is_blocked_but_still_lists_the_item():
    output, _ = render_entry("kimi-k31-pro", ["item:精度验收-toolcall_thinking_effort-max"], None, root=ROOT)
    assert output["status"] == "blocked"
    assert output["items"][0]["id"] == "精度验收-toolcall_thinking_effort-max"
    assert output["problems"][0]["code"] == "entry_service_access_required"


def test_a_wire_item_has_no_external_entry():
    with pytest.raises(ConfigError) as exc:
        render_entry("kimi-k31-pro", ["item:工程验收24"], None, root=ROOT)
    assert exc.value.code == "item_not_external"
