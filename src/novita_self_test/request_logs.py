"""Read existing EPP lifecycle exports and Rust JSON logs without a live log client."""
from __future__ import annotations

import hashlib
from collections import Counter, defaultdict
from pathlib import Path

from .config import ConfigError, canonical_hash, strict_json
from .gateway import valid_id
from .saved_run import read_object, require

_LIFECYCLE = ["EPP received request", "EPP sent request body response(s) to proxy",
              "EPP sent response body back to proxy"]


def _epp(path: Path, index: dict) -> tuple[str, dict]:
    """Use the declared ID namespace. Legacy llm-d exports contain bare request IDs."""
    data = read_object(path)
    namespace = data.get("id_format", "bare")
    require(isinstance(data.get("rows"), list) and namespace in ("bare", "completion_id")
            and data.get("full_id_sequence_checked", True) is True, "invalid EPP lifecycle export")
    matched = {}
    for row in data["rows"]:
        require(isinstance(row, dict) and valid_id(row.get("id")), "invalid EPP identifier")
        key = "chatcmpl-" + row["id"] if namespace == "bare" else row["id"]
        if key not in index:
            continue
        events = row.get("events")
        request = index[key]
        require(key not in matched and type(row.get("ordinal")) is int and row["ordinal"] == request["ordinal"]
                and isinstance(events, list) and all(isinstance(e, dict) for e in events)
                and [e.get("action") for e in events] == _LIFECYCLE
                and events[1].get("target") and events[1]["target"] == request["final"].get("upstream_model"),
                "EPP lifecycle does not match its final gateway attempt")
        matched[key] = row["id"]
    return canonical_hash(data), matched


def _rust(path: Path, index: dict) -> tuple[str, dict]:
    """Project IDs only. Never copy the raw log, span messages, headers or model text."""
    digest = hashlib.sha256()
    events = defaultdict(list)
    try:
        with path.open("rb") as log:
            for line in log:
                digest.update(line)
                if not line.strip():
                    continue
                row = strict_json(line.decode("utf-8"), reject_duplicates=True)
                if not isinstance(row, dict) or row.get("message") != "chat completion finished":
                    continue
                fields = row.get("fields")
                if not isinstance(fields, dict):
                    continue
                key = fields.get("request_id")
                if not valid_id(key) or key not in index:
                    continue
                final = index[key]["final"]
                require(fields.get("model") and fields["model"] == final.get("upstream_model")
                        and ("cluster" not in row or row["cluster"] == final.get("cluster")),
                        "Rust log target differs from the final gateway attempt")
                role = row.get("role", "unknown")
                require(role in ("engine", "prefill", "decode", "unknown"), "invalid Rust event role")
                event = {"role": role}
                for field, source in (("pod_uid", row), ("engine_request_id", fields)):
                    if source.get(field) is not None:
                        require(valid_id(source[field]), "invalid Rust log identity")
                        event[field] = source[field]
                events[key].append(event)
    except ConfigError:
        raise
    except (OSError, ValueError, RecursionError) as exc:
        raise ConfigError("run_evidence_invalid", "cannot read Rust JSON lines") from exc
    return digest.hexdigest(), events


def annotate(joined: dict, gateway: dict, epp: Path | None, rust: Path | None) -> tuple[dict, dict]:
    """Only unique final attempts can attribute logs. Missing and ambiguous joins stay visible."""
    counts = Counter(r.get("upstream_completion_id") for r in gateway["records"])
    index, missing, ambiguous = {}, [], []
    for request in joined["requests"]:
        final = request["final"]
        if not final["attempt"] or request["client_status"] != 200 or final["upstream_status"] != 200:
            continue
        key = final.get("upstream_completion_id")
        if not valid_id(key):
            missing.append(request["ordinal"])
        elif counts[key] != 1:
            ambiguous.append(request["ordinal"])
        else:
            index[key] = request
    hashes, summary = {}, {"eligible": len(index), "missing_ids": missing, "ambiguous_ids": ambiguous}
    if epp:
        hashes["epp"], matched = _epp(epp, index)
        summary["epp_matched"] = len(matched)
        for key, request in index.items():
            request["epp_observed"] = key in matched
            if key in matched:
                request["epp_request_id"] = matched[key]
    if rust:
        hashes["rust_logs"], events = _rust(rust, index)
        states = Counter()
        owners = defaultdict(set)
        for key, legs in events.items():
            for leg in legs:
                if leg.get("engine_request_id"):
                    owners[leg["engine_request_id"]].add(key)
        for key, request in index.items():
            legs = events.get(key, [])
            primary = [e for e in legs if e["role"] != "prefill"]
            prefill_pods = {e["pod_uid"] for e in legs if e["role"] == "prefill" and "pod_uid" in e}
            if (len(primary) > 1 or any(e.get("pod_uid") in prefill_pods for e in primary)
                    or (len(legs) > 1 and any(e["role"] in {"unknown", "engine"} for e in legs))
                    or any(len(owners.get(e.get("engine_request_id"), ())) > 1 for e in legs)):
                state = "ambiguous"
            elif not primary:
                state = "prefill_only" if legs else "missing"
            else:
                state = "matched" if primary[0].get("engine_request_id") else "external_id_only"
            states[state] += 1
            request["rust"] = {"status": state, "legs": legs}
        summary["rust"] = dict(sorted(states.items()))
    return summary, hashes
