"""Print an external suite's entry point. Never execute it, never score it.

Accuracy belongs to the suite that owns the tasks and the reward computation.
This module resolves a requirement row into the command and environment the
session must run itself, with the credential kept as an indirection so a printed
plan can be pasted into a shell without leaking a key.
"""

from __future__ import annotations

import shlex
import sys
from pathlib import Path
from typing import Any

from .config import ConfigError, ServiceAccess, find_secret, redact, workspace_root
from .contracts import SCHEMA_VERSION
from .requirements import load_documents
from .model_contract import load_profile


def entry_rows(model: str, selectors: list[str] | None, *, root: Path | None = None) -> list[dict[str, Any]]:
    root = (root or workspace_root()).resolve()
    want = {value[len("item:"):] for value in selectors or [] if value.startswith("item:")}
    rows = []
    for document in load_documents(model, root=root):
        for item in document["items"]:
            if want and item["id"] not in want:
                continue
            if item["entry"] != "external":
                continue
            rows.append({"id": item["id"], "requirement": item["requirement"],
                         "official_result": item.get("official_result"),
                         "method": item.get("method"), "revision": document["document"]["revision"]})
    if want:
        found = {row["id"] for row in rows}
        unknown = sorted(want - found)
        if unknown:
            raise ConfigError("item_not_external",
                              f"item has no external entry point: {', '.join(unknown)}",
                              expected="an item whose entry is 'external'", actual=unknown, path=["select"])
    return rows


def render_entry(model: str, selectors: list[str] | None, service: ServiceAccess | None, *,
                 root: Path | None = None) -> dict[str, Any]:
    root = (root or workspace_root()).resolve()
    if service is not None and service.model_family != model:
        raise ConfigError("model_mismatch", "external entry and service select different contracts")
    suites = load_profile(model, root)["contract"]["suites"]
    rows = entry_rows(model, selectors, root=root)
    problems = []
    rendered = []
    for row in rows:
        command = None
        method = row.get("method") or ""
        if method.startswith("KVV:") and method[4:] not in suites:
            raise ConfigError("official_suite_unknown", "suite is not registered for this contract")
        if service is not None and suites:
            command = build_command(row, service, root)
        elif service is None and row["method"]:
            problems.append({"code": "entry_service_access_required",
                             "message": "pass --service-access to resolve the command",
                             "expected": None, "actual": None, "path": ["items", row["id"]]})
        rendered.append({**row, "command": command})
    text = "\n".join(row["command"] or "" for row in rendered if row.get("command"))
    if secret := find_secret(rendered):
        raise ConfigError("credential_material_forbidden", secret)
    return redact({
        "schema_version": SCHEMA_VERSION, "kind": "item_entry", "status": "blocked" if problems else "ready",
        "endpoint_requests": 0, "executed": False, "scored": False,
        "model": model, "items": rendered, "problems": problems,
        "env": ({"KIMI_VENDOR_BASE_URL": "<- base_url",
                 "KIMI_VENDOR_API_KEY": f"<- environment variable {service.api_key_env}",
                 "HARBOR_MODEL": "<- 'kimi/' + served_model",
                 "KIMI_MODEL_THINKING_KEEP": "all",
                 "KVV_CHECKOUT": "<- Kimi-Vendor-Verifier checkout; see sources/provenance.yaml"} if service and suites else {}),
        "warning": "Printed only. This repository does not execute, parse or score this entry; "
                   "the suite's own result is the result.",
    }), text


def build_command(row: dict[str, Any], service: ServiceAccess, root: Path) -> str:
    """Resolve the row's method into a runnable command line.

    Two forms resolve here: a bundled launcher, and a ``KVV:<suite>`` name that
    this repository's own ``suite run`` subcommand accepts. Anything else stays a
    name, not a path this repository may guess at, so it stays unresolved.
    """
    method = row.get("method") or ""
    if method.startswith("KVV:"):
        suite = method[len("KVV:"):]
        return (f"{shlex.quote(_harness_command())} suite run --suite {shlex.quote(suite)} "
                f'--checkout "$KVV_CHECKOUT" --service-access <service-access.json> --execute '
                f"# served_model={shlex.quote(service.served_model)}")
    launcher = root / "examples/accuracy-launch.sh"
    if method.startswith(("kimi-cli", "KVV")) and launcher.is_file():
        return (f"{shlex.quote(str(launcher))} <service-access.json> <path-to-run_smoke_vendor.sh> "
                f"# served_model={shlex.quote(service.served_model)}")
    return ""


def _harness_command() -> str:
    launcher = Path(sys.executable).parent / "kimi-harness"
    return str(launcher) if launcher.is_file() else "kimi-harness"

