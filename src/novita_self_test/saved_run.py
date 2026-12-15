"""Read archived v1 receipts without re-running their producer or consulting a credential."""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path

from .config import (ConfigError, ServiceAccess, canonical_hash, find_secret, redact, safe_path,
                     strict_json, workspace_root)
from .contracts import SCHEMA_VERSION, validate_contract
from .execution_plan import load_plan
from .item_rollup import item_gate, item_verdict
from .reporting import summarize
from .target_contract import gate_summary
from .report_comparison import load_report


def require(condition, message):
    if not condition:
        raise ConfigError("run_evidence_invalid", message)


def read_object(path: Path, schema: str | None = None) -> dict:
    try:
        data = strict_json(path.read_text(encoding="utf-8"), reject_duplicates=True)
        if not isinstance(data, dict):
            raise ValueError
        if schema:
            validate_contract(data, schema)
        return data
    except (OSError, ValueError, ConfigError, RecursionError) as exc:
        # Never echo raw gateway fields, HTTP bodies or schema error instances.
        raise ConfigError("run_evidence_invalid", "cannot read a valid evidence object") from exc


def _coord(row):
    return tuple(row.get(k) for k in ("id", "repeat", "group", "step", "mode"))


def request_controls(body: dict) -> dict:
    """Project only public control values. Omit text, arbitrary template options and credential material."""
    result = {k: body[k] for k in ("temperature", "top_p", "frequency_penalty", "presence_penalty", "n")
              if type(body.get(k)) in (int, float)}
    tiers = ("low", "medium", "high", "max", "none")
    if body.get("reasoning_effort") in tiers:
        result["reasoning_effort"] = body["reasoning_effort"]
    for key, fields in (("thinking", ("type", "keep", "effort")),
                        ("chat_template_kwargs", ("thinking", "enable_thinking", "keep", "reasoning_effort", "thinking_effort"))):
        if isinstance(options := body.get(key), dict):
            result[key] = {k: options[k] for k in fields if k in options
                           and (options[k] in (*tiers, "enabled", "disabled", "all", "interleaved", None)
                                or isinstance(options[k], bool))}
    return result


@dataclass(frozen=True)
class Receipt:
    ordinal: int
    request_sha256: str
    status: int | None
    headers: dict
    usage: dict
    coordinate: tuple
    controls: dict
    started_at: str | None = None
    ended_at: str | None = None


@dataclass(frozen=True)
class SavedRun:
    plan: dict
    report: dict
    report_sha256: str
    receipts: list[Receipt]
    directory: Path

    def measurement_requests(self, rules: dict | None = None) -> dict[int, list[str]]:
        """Select the actual denominator independently of the availability of traces."""
        if rules is None:
            rules = {(row["case"], row["step"]): row["fields"]
                     for row in self.plan.get("measurement_requirements", [])}
        result = {}
        for receipt in self.receipts:
            case, _, _, step, _ = receipt.coordinate
            wire = self.report["results"][receipt.ordinal - 1]
            if (receipt.status == 200 and wire["status"] in {"passed", "observed"}
                    and (case, step) in rules):
                result[receipt.ordinal] = rules[case, step]
        return result

    def by_trace(self, header: str) -> dict[str, Receipt]:
        index = {}
        for receipt in self.receipts:
            trace = receipt.headers.get(header)
            if not trace or str(trace).lower() in {"none", "null"}:
                continue
            require(isinstance(trace, str) and not find_secret(trace) and trace not in index,
                    "ambiguous or unsafe response trace")
            index[trace] = receipt
        return index


def _request_matches(evidence: dict, plan: dict, unit: dict) -> bool:
    """For a redacted static fixture verify both representations against the frozen plan."""
    if canonical_hash(evidence["request"]) == evidence["request_sha256"]:
        return True
    if (unit["binding_sha256"] != canonical_hash(None)
            or unit["request_sha256"] != evidence["request_sha256"]):
        return False
    from .protocols import resolve_protocol
    from .request_preparation import materialize_step

    try:
        case = next(c for c in plan["cases"] if c["id"] == unit["id"])
        step = case["steps"][unit["step"]]
        path = step["request_fixture"]
        root = workspace_root()
        if hashlib.sha256(safe_path(root, path).read_bytes()).hexdigest() != plan["inputs"][path]:
            return False
        request = materialize_step(step, case, ServiceAccess.from_dict(plan["target"]), unit["mode"], root,
                                   token_field=plan["execution"]["token_parameter"],
                                   protocol=resolve_protocol(plan["contract_authority"]["stream_protocol"]))
    except (StopIteration, KeyError, IndexError, TypeError, ValueError, ConfigError, OSError):
        return False
    return (canonical_hash(request) == unit["request_sha256"]
            and canonical_hash(redact(request)) == canonical_hash(evidence["request"]))


# These v1 producers excluded uncovered wire rows from their stored item gate.
# The frozen plan pins the producer. A label inside the report cannot opt a run out.
_WITNESS_ONLY_GATE = {
    "029be35287c747e6ea2fd71f8c24cfafc189429d61ef7261419b5472adc66521",  # 1c7e27b
    "c111182440cdf17d406983433755d74ef443be92fe516573baa5baa257290b5b",  # ab4d0a9
    "81e0eff9fcf11ae4b0d16894512023332dc49fb8bec2eb1c13977aa1b8ad6b87",  # eac66f2
}


def _verify_summaries(plan: dict, report: dict) -> None:
    results, items = report["results"], report["items"]
    gate = gate_summary(plan["cases"], results, plan["repeat"], items)
    recorded = report["gate_summary"]
    require(all(recorded.get(k) == v for k, v in gate.items() if k != "scope"),
            "case gate differs from the recorded units")
    require(("items" in recorded) == bool(items), "item gate differs from the run")
    if items:
        legacy = plan["producer"]["source_sha256"] in _WITNESS_ONLY_GATE
        expected = item_gate([row for row in items if not (
            legacy and row["entry"] == "wire" and row["coverage"] == "gap")])
        require(all(recorded["items"].get(k) == v for k, v in expected.items() if k != "scope"),
                "item gate differs from the recorded units")
    if "summary" in report:
        expected = summarize(items, results, plan.get("selection"), report["stop_reason"])
        require(canonical_hash(expected) == canonical_hash(report["summary"]),
                "diagnostic summary differs from the recorded units")


def read_run(directory: Path) -> SavedRun:
    """Check byte bindings and identities. Keep original endpoint verdicts and redactions."""
    directory = directory.resolve()
    plan = load_plan(safe_path(directory, "plan.json"))
    report_path = safe_path(directory, "report.json")
    report_hash = hashlib.sha256(report_path.read_bytes()).hexdigest()
    report = load_report(report_path)
    require(hashlib.sha256(report_path.read_bytes()).hexdigest() == report_hash, "report changed while reading")
    require(plan["schema_version"] == report["schema_version"] == SCHEMA_VERSION
            and plan["plan_sha256"] == canonical_hash({k: v for k, v in plan.items() if k != "plan_sha256"})
            and all(plan.get(k) == report.get(k) for k in ("plan_sha256", "model", "contract", "target", "repeat"))
            and ("producer" not in report or report["producer"] == plan["producer"])
            and plan["target"] and plan["request_budget"] == report["planned_requests"] == len(plan["units"]),
            "expected a matching v1 plan and report")
    units = {_coord(u): u for u in plan["units"]}
    require(len(units) == len(plan["units"]), "duplicate plan coordinates")
    supported = [_coord(row) for row in report["results"] if row["status"] not in {"unsupported", "contract_unknown"}]
    require(supported == list(units), "result order or coordinates differ from the frozen plan")
    pending = {c["id"] for c in plan["cases"] if c["missing_requirements"]}
    receipts = []
    for ordinal, result in enumerate(report["results"], 1):
        if result["status"] in {"unsupported", "contract_unknown"}:
            require(result["id"] in pending and not result.get("evidence"), "unexpected unsupported case")
            pending.remove(result["id"])
            continue
        coord = _coord(result)
        unit = units.pop(coord, None)
        require(unit is not None, "missing or duplicate result coordinates")
        name = result.get("evidence")
        if not name:
            require(result["status"] == "not_run" and report["stop_reason"], "missing receipt")
            continue
        expected_name = f"{coord[0]}-{coord[1]}-{coord[2]}-{coord[4]}-{coord[3]}.json"
        require(name == expected_name, "unexpected receipt filename")
        path = safe_path(directory, name)
        raw = path.read_bytes()
        require(hashlib.sha256(raw).hexdigest() == result.get("evidence_sha256"), "receipt digest mismatch")
        try:
            evidence = strict_json(raw.decode("utf-8"), reject_duplicates=True)
            validate_contract(evidence, "evidence.schema.json")
        except (ValueError, ConfigError, RecursionError) as exc:
            raise ConfigError("run_evidence_invalid", "invalid receipt") from exc
        require(canonical_hash(evidence["result"]) == canonical_hash({k: v for k, v in result.items()
                                                                     if k != "evidence_sha256"})
                and evidence["binding_sha256"] == unit["binding_sha256"]
                and evidence["template_request_sha256"] == unit["request_sha256"]
                and canonical_hash(evidence["expect"]) == unit["expect_sha256"]
                and _request_matches(evidence, plan, unit)
                and (unit["binding_sha256"] != canonical_hash(None)
                     or evidence["request_sha256"] == unit["request_sha256"]),
                "receipt request, binding, assertion or result mismatch")
        if not evidence["request_sent"]:
            require(result["status"] in {"not_run", "execution_invalid"}, "unexpected unsent request")
            continue
        require(result["status"] != "not_run", "unexpected sent request")
        response = evidence["response"] or {}
        usage = response.get("usage")
        timing = response.get("timing", {})
        receipts.append(Receipt(ordinal, evidence["request_sha256"], response.get("status"),
                                response.get("headers") or {}, usage if isinstance(usage, dict) else {},
                                coord, request_controls(evidence["request"]),
                                timing.get("started_at"), timing.get("ended_at")))
    require(not units and not pending and len(receipts) == report["actual_requests"], "incomplete run manifest")
    # Check the aggregate against the receipt-bound units, including shared rows.
    by_case = {}
    for result in report["results"]:
        by_case.setdefault(result["id"], []).append(result)
    require(set(by_case) == {case["id"] for case in plan["cases"]}, "case set differs from plan")
    items = {item["id"]: item for item in report["items"]}
    require(len(items) == len(report["items"]) and set(items) == {i["id"] for i in plan["items"]},
            "item set differs from plan")
    require(list(items) == [i["id"] for i in plan["items"]], "item order differs from plan")
    suites = {s["suite"]: s for s in report["official_suites"]}
    require(len(suites) == len(report["official_suites"]), "duplicate official suite summary")
    relays = {name: {**s, "problems": [{"code": code} for code in s["problem_codes"]],
                     "unfetched_lfs": s["has_unfetched_lfs"]} for name, s in suites.items()
              if all(k in s for k in ("problem_codes", "has_unfetched_lfs", "exit_code", "executed"))}
    for raw_item in plan["items"]:
        actual = items[raw_item["id"]]
        require(all(actual.get(k) == raw_item.get(k) for k in
                    ("entry", "mandatory", "coverage", "group", "stage")), "item metadata differs from plan")
        if raw_item["entry"] == "wire":
            computed = item_verdict(raw_item, by_case, set(by_case))
            # Older v1 reports omitted nested problem codes. Recover them from the receipts.
            require(all(actual.get(k) == computed[k] for k in
                        ("mandatory", "coverage", "entry", "witnesses", "missing_witnesses", "verdict"))
                    and all(actual.get(k) == computed.get(k) for k in ("aggregate_of", "other_assertions", "conflicts")),
                    "item verdict differs from the recorded units")
        else:
            name = (raw_item.get("method") or "").removeprefix("KVV:")
            if name not in suites or name in relays:
                computed = item_verdict(raw_item, by_case, set(by_case), relays)
                require(all(actual.get(k) == computed.get(k) for k in ("verdict", "suite")),
                        "external item disagrees with its recorded suite")
            else:
                require(actual["verdict"] != "passed", "legacy suite evidence cannot establish a pass")
    _verify_summaries(plan, report)
    return SavedRun(plan, report, report_hash, receipts, directory)
