"""Source adapters have a separate, digest-bound protocol and cannot supply live evidence."""
from __future__ import annotations

import copy
import json

import pytest

from novita_self_test import engine_replay
from novita_self_test.cli import main
from novita_self_test.config import ServiceAccess
from novita_self_test.execution_plan import create_plan
from novita_self_test.model_contract import contract_reads

REV = "1" * 40


@pytest.fixture(scope="module")
def plan(tmp_path_factory):
    service = ServiceAccess("kimi-k31-pro", "https://offline.invalid/v1", "kimi-k3.1", "UNSET", {}, "kimi")
    with contract_reads():
        doc = create_plan(model=service.model_family, selectors=["共享-validate-01"], service=service)
    path = tmp_path_factory.mktemp("frontend") / "plan.json"
    path.write_text(json.dumps(doc))
    return path


def probe():
    producer = dict(revision=REV, rust_tree="2"*40, tokenizer="test-bytes", variant="kimi_k31",
                    sampling_hints="empty", probe_source_sha256="3"*64, binary_sha256="4"*64,
                    adapter_sha256="5"*64, cargo_lock_sha256="6"*64)
    observed = dict(rendered_channel="think", rendered_effort="max", normalized_keep={"present": False},
                    temperature=1, top_p=0.949999988, presence_penalty=0, frequency_penalty=0, n=1)
    return dict(id="1", stage="prepared", producer=producer, history_nonempty=0, max_tokens=64,
                observed=observed, controls={"enabled": True, "effort": "max"}, channel="think",
                normalized_effort=None, fallback_effort=None)


def test_source_replay_preserves_mismatch_and_never_forwards_oracles(plan, tmp_path, monkeypatch, capsys):
    def exchange(adapter, rows, timeout):
        assert len(rows) == 1 and rows[0]["id"] == "1" and set(rows[0]) == {"id", "request"}
        assert "thinking" not in rows[0]["request"] and "messages" in rows[0]["request"]
        return [json.dumps(probe())], "private debug output", [], "passed"

    monkeypatch.setattr(engine_replay, "exchange", exchange)
    monkeypatch.setattr(ServiceAccess, "credential", lambda *_: pytest.fail("unexpected credential"))
    path = tmp_path / "replay.json"
    args = ["engine", "replay", "--plan", str(plan), "--adapter", "local", "--revision", REV, "--out", str(path)]
    assert main(args) == 1
    output = capsys.readouterr().out
    assert "private debug" not in output and '"messages"' not in output
    r = json.loads(output)
    assert r == json.loads(path.read_text())
    assert r["source"] == "source_replay" and r["report_sha256"] is None and r["endpoint_requests"] == 0
    assert r["prepared"] == 1 and r["mismatched_checks"] == 1
    assert [c for c in r["records"][0]["checks"] if c["mismatches"]] == [
        {"item": "工程验收59", "missing": [], "mismatches": ["normalized_keep"]}]
    assert main(args) == 2
    assert json.loads(path.read_text()) == r


@pytest.mark.parametrize("fault", ["revision", "id", "mixed", "duplicate", "leak", "invalid", "extra"])
def test_bad_probe_is_rejected(fault):
    from novita_self_test.config import ConfigError

    row = copy.deepcopy(probe())
    if fault == "revision":
        row["producer"]["revision"] = "7"*40
    if fault == "id":
        row["id"] = "2"
    if fault == "mixed":
        row["channel"] = "response"
    if fault == "leak":
        row["prompt_text"] = "private"
    if fault == "extra":
        row["observed"]["reasoning_content"] = "private"
    if fault == "invalid":
        row["observed"]["temperature"] = True
    text = json.dumps(row)
    if fault == "duplicate":
        text = '{"id":"1",' + text[1:]
    with pytest.raises(ConfigError) as exc:
        engine_replay._adapter_row(text, "1", REV)
    assert exc.value.code == "engine_replay_invalid" and "private" not in str(exc.value)


def test_source_replay_cannot_be_a_capture(tmp_path):
    from novita_self_test.config import ConfigError
    from novita_self_test.saved_run import read_object
    path = tmp_path / "source.json"
    path.write_text(json.dumps({"kind": "engine_replay", "source": "source_replay", "records": [probe()]}))
    for schema in ("engine-capture.schema.json", "thinking-observations.schema.json", "engine-evidence.schema.json"):
        with pytest.raises(ConfigError):
            read_object(path, schema)
