"""Offline identity checks for a single deployment window. No registry or cluster access."""
from __future__ import annotations

import re
from collections import Counter
from datetime import datetime
from pathlib import Path

from .config import canonical_hash, find_secret
from .saved_run import SavedRun, read_object, require


def declared_target(run: SavedRun) -> dict:
    """Report public labels without copying credentials, headers, URLs or local paths."""
    target = run.plan["target"]
    fields = ("served_model", "deployment_id", "runtime_id", "engine", "engine_version", "gateway")
    return {k: target[k] for k in fields if target.get(k) and not find_secret(target[k])
            and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9./_:@+-]{0,255}", target[k])
            and "://" not in target[k]}


def bound_export(run: SavedRun, path: Path, schema: str, cluster: str | None) -> dict:
    data = read_object(path, schema)
    target = run.plan["target"]
    require(not find_secret(data), "unsafe evidence fields")
    require(data["plan_sha256"] == run.plan["plan_sha256"] and data["report_sha256"] == run.report_sha256,
            "export belongs to a different run")
    require(target.get("runtime_id") == data["runtime_id"] and data["served_model"] == target["served_model"],
            "export differs from the bound runtime or served model")
    require(not cluster or data["cluster"] == cluster, "deployment cluster mismatch")
    return data


def _repo(name: str) -> str:
    return name.rstrip("/").removesuffix(".git").removeprefix("https://github.com/").removeprefix("git@github.com:")


def _time(value: str) -> datetime:
    try:
        observed = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        observed = None
    require(observed and observed.tzinfo, "observation needs an ISO timestamp with an offset")
    return observed


def _window(run: SavedRun, data: dict) -> bool:
    start = _time(data["before"]["observed_at"])
    end = _time(data["after"]["observed_at"])
    require(start < end, "invalid observation window")
    complete = bool(run.receipts)
    for receipt in run.receipts:
        if receipt.started_at is None or receipt.ended_at is None:
            complete = False
            continue
        require(start <= _time(receipt.started_at) <= _time(receipt.ended_at) <= end,
                "deployment snapshots do not bracket this request")
    return complete


def _snapshot(data: dict, key: str) -> dict:
    snap = {k: v for k, v in data[key].items() if k != "observed_at"}
    pods = snap["replicas"]
    require(all(type(n) is int for n in data["expected_replicas"].values())
            and type(snap["manifest_version"]) is int, "invalid replica counts or manifest version")
    require(len({p["uid"] for p in pods}) == len(pods)
            and Counter(p["role"] for p in pods) == data["expected_replicas"],
            "duplicate or incomplete deployment replica set")
    require(all(p["image_digest"] == data["runtime_id"].rsplit("@", 1)[-1] for p in pods),
            "mixed deployment or image does not match the runtime digest")
    return {**snap, "replicas": sorted(pods, key=lambda p: p["uid"])}


def deployment_identity(run: SavedRun, path: Path, cluster: str | None, engine: dict | None) -> dict:
    """Check operator-supplied snapshots. A matching revision alone cannot prove image origin."""
    data = bound_export(run, path, "deployment-evidence.schema.json", cluster)
    target = run.plan["target"]
    require(data["deployment_id"] == target.get("deployment_id"), "deployment identity differs from plan")
    bracketed = _window(run, data)
    before = _snapshot(data, "before")
    require(before == _snapshot(data, "after"), "deployment changed during the run")
    digest = before["replicas"][0]["image_digest"]
    build = data.get("build")
    if build:
        require(build["image_digest"] == digest, "build refers to a different image")
        pins = [r for r in target.get("source_targets", []) if r.get("commit")]
        declared = {r["commit"] for r in pins if _repo(r["repo"]) == _repo(build["repo"])}
        require(not pins or declared == {build["revision"]}, "build differs from the declared sources")
        capture = (engine or {}).get("capture")
        require(not capture or capture["revision"] == build["revision"], "engine capture differs from the build")
    return {"source": data["source"], "sha256": canonical_hash(data), "cluster": data["cluster"],
            "deployment_id": data["deployment_id"], "runtime_id": data["runtime_id"],
            "window_checked": bracketed, "before": data["before"]["observed_at"], "after": data["after"]["observed_at"],
            "manifest_version": before["manifest_version"], "image_tag": before["image_tag"],
            "image_digest": digest, "replicas": data["expected_replicas"],
            "source_link": "provided" if build else "unconfirmed", "build": build,
            "artifacts": {k: v for k, v in before.items() if k not in {"replicas", "image_tag", "manifest_version"}},
            "status": ("diagnostic" if data["source"] == "loopback" else
                       "consistent" if bracketed else "unconfirmed")}
