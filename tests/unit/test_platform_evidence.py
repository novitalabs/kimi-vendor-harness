"""Purely local records. No collector, cluster, credential or serving process is needed."""
from __future__ import annotations

import copy
import hashlib
import json
from collections import Counter

import pytest

from novita_self_test.config import ConfigError, canonical_hash
from novita_self_test.deployment_evidence import deployment_identity
from novita_self_test.platform_evidence import platform_evidence
from novita_self_test.protocols import KIMI
from novita_self_test.saved_run import Receipt, SavedRun

DIGEST = "sha256:" + "d" * 64
RUNTIME = "fixture@" + DIGEST
REVISION = "a" * 40
COMMON = {"schema_version": 1, "source": "loopback", "runtime_id": RUNTIME, "cluster": "fixture",
          "served_model": "alias", "plan_sha256": "1" * 64, "report_sha256": "2" * 64}


@pytest.fixture
def run(tmp_path):
    target = {"runtime_id": RUNTIME, "deployment_id": "d-1", "served_model": "alias",
              "source_targets": [{"repo": "https://github.com/test/engine.git", "commit": REVISION}]}
    plan = {"target": target, "plan_sha256": COMMON["plan_sha256"], "contract": {"protocol": KIMI.name}}
    return SavedRun(plan, {"results": []}, COMMON["report_sha256"], [], tmp_path)


def write(run, value):
    path = run.directory / "export.json"
    path.write_text(json.dumps(value))
    return path


@pytest.fixture
def deployment():
    sample = {"observed_at": "2026-12-15T00:00:00Z", "manifest_version": 68, "image_tag": "test:tag", "tokenizer_sha256": "a" * 64,
              "replicas": [{"role": role, "uid": uid, "image_digest": DIGEST}
                           for role, uid in (("prefill", "p1"), ("decode", "d1"))]}
    return {**COMMON, "kind": "deployment_evidence", "deployment_id": "d-1",
            "expected_replicas": {"prefill": 1, "decode": 1}, "before": sample, "after": {**copy.deepcopy(sample), "observed_at": "2026-12-15T00:04:00Z"},
            "build": {"repo": "test/engine", "revision": REVISION, "image_digest": DIGEST,
                      "binary_sha256": "a" * 64, "provenance_sha256": "3" * 64}}


def test_identity_separates_replica_agreement_from_build_provenance(run, deployment):
    deployment["after"]["replicas"].reverse()
    view = deployment_identity(run, write(run, deployment), "fixture", None)
    assert view["source_link"] == "provided" and view["status"] == "diagnostic"
    with pytest.raises(ConfigError):
        deployment_identity(run, write(run, deployment), "fixture", {"capture": {"revision": "b" * 40}})
    del deployment["build"]
    deployment["source"] = "platform"
    view = deployment_identity(run, write(run, deployment), "fixture", None)
    assert view["source_link"] == "unconfirmed" and view["status"] == "unconfirmed"
    run.receipts.append(Receipt(1, "a" * 64, 200, {}, {}, (), {}, "2026-12-15T08:01:00+08:00", "2026-12-15T08:02:00+08:00"))
    view = deployment_identity(run, write(run, deployment), "fixture", None)
    assert view["window_checked"] and view["status"] == "consistent"
    deployment["after"]["observed_at"] = "2026-12-15T00:01:59Z"
    with pytest.raises(ConfigError):
        deployment_identity(run, write(run, deployment), "fixture", None)


@pytest.mark.parametrize("change", [
    lambda d: d.update(plan_sha256="0" * 64), lambda d: d.update(report_sha256="0" * 64),
    lambda d: d.update(runtime_id="other"), lambda d: d.update(served_model="other"),
    lambda d: d.update(deployment_id="other"), lambda d: d.update(cluster="other"),
    lambda d: d["after"].update(observed_at="2026-12-15T07:59:59+08:00"),
    lambda d: d["before"].update(observed_at="2026-12-15T08:00:00.000"),
    lambda d: d["after"].update(manifest_version=69), lambda d: d["before"]["replicas"].pop(),
    lambda d: d["after"]["replicas"][0].update(uid="d1"),
    lambda d: d["after"]["replicas"][0].update(uid="replacement"),
    lambda d: d["after"]["replicas"][0].update(image_digest="sha256:" + "f" * 64),
    lambda d: d["build"].update(revision="f" * 40), lambda d: d["build"].update(repo="other/engine"),
    lambda d: d["build"].update(image_digest="sha256:" + "f" * 64),
    lambda d: d["after"].update(tokenizer_sha256="b" * 64), lambda d: d.update(prompt="redacted"),
])
def test_mixed_deployments_and_unbound_claims_are_rejected(run, deployment, change):
    change(deployment)
    with pytest.raises(ConfigError):
        deployment_identity(run, write(run, deployment), "fixture", None)


def sample(run, stream):
    categories = ("text_chat", "image_chat", "text_claw", "image_claw")
    models = {key: "meter-" + key for key in categories}
    gateway = {"trace_header": "x-trace-id", "records": []}
    data = {**COMMON, "kind": "platform_evidence", "artifact_sha256": "9" * 64,
            "metering_models": models, "records": []}
    for i, reason in enumerate(sorted(KIMI.abnormal_endings), start=1):
        key = categories[(i - 1) % len(categories)]
        trace = f"trace-{i}"
        content = [{"type": "image_url"}] if key.startswith("image") else "fixture"
        request = {"messages": [{"role": "user", "content": content}]}
        uid = canonical_hash(request)
        usage = {"prompt_tokens": i, "completion_tokens": 1, "total_tokens": i + 1}
        headers = {"x-trace-id": trace, "content-type": "text/event-stream" if stream else "application/json"}
        envelope = {"id": trace, "object": "chat.completion", "model": "alias", "created": 1}
        if stream:
            envelope["object"] = "chat.completion.chunk"
            frames = [{"choices": [{"index": 0, "delta": {"role": "assistant"}, "finish_reason": None}]},
                      {"choices": [{"index": 0, "delta": {}, "finish_reason": reason}]},
                      {"choices": [], "usage": usage}]
            raw = "".join("data: " + json.dumps({**envelope, **f}) + "\n\n" for f in frames) + "data: [DONE]\n\n"
        else:
            raw = json.dumps({**envelope, "usage": usage, "choices": [
                {"index": 0, "message": {"role": "assistant", "content": "text"}, "finish_reason": reason}]})
        path = run.directory / f"{i}.json"
        path.write_text(json.dumps({"request": request, "response": {
            "raw": raw, "headers": headers, "raw_bytes_sha256": hashlib.sha256(raw.encode()).hexdigest()}}))
        run.report["results"].append({"evidence": path.name, "evidence_sha256": hashlib.sha256(path.read_bytes()).hexdigest()})
        run.receipts.append(Receipt(i, uid, 200, headers, usage, ("test", i, 0, 0, "stream" if stream else "nonstream"), {}))
        link = {"trace_id": trace, "request_sha256": uid, "attempt": 2, "upstream_completion_id": f"final-{i}"}
        gateway["records"].append({**link, "upstream_status": 200, "client_status": 200,
                                   "cluster": "fixture", "input_tokens": i, "output_tokens": 1})
        data["records"].append({**link, "otel": {"gateway_trace_id": f"{i:032x}", "server_trace_id": f"{i:032x}",
                                                 "gateway_span_id": "a" * 16, "server_parent_span_id": "a" * 16,
                                                 "server_span_id": "b" * 16},
                                "usage": {"category": key, "model_id": models[key], "input_tokens": i, "output_tokens": 1},
                                "finish_reason": reason})
    data["gateway_sha256"] = canonical_hash(gateway)
    return data, gateway


@pytest.mark.parametrize("stream", [True, False])
def test_trace_metering_and_the_six_extended_reasons_are_corroborated(run, stream):
    data, gateway = sample(run, stream)
    result = platform_evidence(run, write(run, data), gateway, "fixture")
    rows = result["items"]
    assert rows["工程验收5"]["spans"] == 6
    assert rows["工程验收6"]["coverage"] == "complete"
    assert sum(b["input_tokens"] for b in rows["工程验收6"]["usage"].values()) == 21
    assert rows["工程验收44"]["reasons"] == Counter(KIMI.abnormal_endings)
    data["records"] = data["records"][:1]
    del data["records"][0]["otel"]
    partial = platform_evidence(run, write(run, data), gateway, "fixture")["items"]
    assert partial["工程验收5"]["coverage"] == "missing"
    assert partial["工程验收6"]["coverage"] == partial["工程验收44"]["coverage"] == "partial"


@pytest.mark.parametrize("change", [
    lambda d: d.update(gateway_sha256="0" * 64),
    lambda d: d["records"].append(d["records"][0]),
    lambda d: d["records"][0].update(attempt=1),
    lambda d: d["records"][0].update(upstream_completion_id="unlinked"),
    lambda d: d["records"][0].update(trace_id="other"),
    lambda d: d["records"][0].update(finish_reason="stop"),
    lambda d: d["records"][0].update(finish_reason=d["records"][1]["finish_reason"]),
    lambda d: d["records"][0]["otel"].update(server_trace_id="f" * 32),
    lambda d: d["records"][0]["otel"].update(server_parent_span_id="f" * 16),
    lambda d: d["records"][0]["usage"].update(input_tokens=900),
    lambda d: d["records"][0]["usage"].update(model_id="other"),
    lambda d: d["records"][0]["usage"].update(model_id="meter-image_chat", category="image_chat"),
    lambda d: d["records"][0].update(messages=["private"]),
])
def test_platform_conflicts_are_rejected(run, change):
    data, gateway = sample(run, False)
    change(data)
    with pytest.raises(ConfigError):
        platform_evidence(run, write(run, data), gateway, "fixture")
