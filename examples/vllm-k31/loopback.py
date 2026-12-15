"""Exercise same-request correlation with native frontend controls and synthetic responses.

The only listener is on 127.0.0.1. The supplied adapter must be a trusted local
build of probe.rs. Neither the fixture replies nor the measurements certify a deployment.
"""
from __future__ import annotations

import argparse
import importlib.util
import io
import json
import os
from pathlib import Path
import secrets
import subprocess
import threading
from http.server import ThreadingHTTPServer

from novita_self_test.capability_runtime import run_plan
from novita_self_test.config import ServiceAccess, canonical_hash
from novita_self_test.contracts import json_text
from novita_self_test.engine_evidence import import_engine
from novita_self_test.engine_replay import _adapter_row
from novita_self_test.execution_plan import create_plan
from novita_self_test.gateway import import_fusion
from novita_self_test.model_contract import contract_reads
from novita_self_test.run_review import markdown, review
from novita_self_test.saved_run import read_run, request_controls
from novita_self_test.thinking_verification import verify_thinking


def exercise(adapter: Path, revision: str, out: Path):
    spec = importlib.util.spec_from_file_location("fixture", Path(__file__).parents[1] / "contract-loopback.py")
    fixture = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fixture)
    events, captures = [], {}
    model = "moonshotai/Kimi-K3.1-Pro"

    class Handler(fixture.Handler):
        # The native validator owns temperature admission in this exercise.
        faults = {"wrong_temperature_status"}

        def do_POST(self):
            raw = self.rfile.read(int(self.headers["Content-Length"]))
            self.rfile = io.BytesIO(raw)
            trace = secrets.token_hex(16)
            forwarded = {**json.loads(raw), "model": model}
            line = json.dumps({"id": trace, "request": forwarded}) + "\n"
            proc = subprocess.run([str(adapter)], input=line, text=True, capture_output=True, timeout=15, check=True)
            reply = _adapter_row(proc.stdout, trace, revision)
            self.trace, self.body, self.reply = trace, forwarded, reply
            if reply["stage"] != "prepared":
                error = {"type": "invalid_request_error", "param": reply.get("param"),
                         "message": reply.get("error_field") or "invalid request"}
                self._send(reply.get("status", 500), json.dumps({"error": error}).encode(), "application/json", {})
                return
            super().do_POST()

        def _send(self, status, body, content_type, headers):
            completion = "fixture-" + self.trace
            digest = canonical_hash(self.body)
            event = {"trace_id": self.trace, "attempt": 1, "upstream_status": status, "client_status": status,
                     "upstream_completion_id": completion, "upstream_model": model, "inference_cluster_id": "local",
                     "upstream_request_sha256": digest, "request_body_keys": sorted(self.body)}
            if "reasoning_effort" in self.body:
                event["upstream_reasoning_effort"] = self.body["reasoning_effort"]
            events.append(event)
            if status == 200 and self.reply["stage"] == "prepared":
                captures[self.trace] = {
                    "model": model, "attempt": 1, "upstream_completion_id": completion,
                    "engine_request_id": "local-" + self.trace, "ingress_sha256": digest,
                    "ingress": request_controls(self.body), "observed": self.reply["observed"],
                    "frontend": {k: self.reply[k] for k in
                                 ("normalized_effort", "fallback_effort", "history_nonempty", "max_tokens")}}
            super()._send(status, body, content_type, {**headers, "X-Trace-Id": self.trace})

    def save(name, value):
        path = out / name
        with path.open("x", encoding="utf-8") as f:
            f.write(json_text(value))
        return path

    out.mkdir(parents=True, exist_ok=False)
    os.environ.update(NVST_RESULTS_ROOT=str(out), NO_PROXY="127.0.0.1", no_proxy="127.0.0.1",
                      KVH_LOCAL_ONLY=secrets.token_hex(24))
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        service = ServiceAccess("kimi-k31-pro", f"http://127.0.0.1:{server.server_port}/v1",
                                "moonshotai/kimi-k3.1-pro-h", "KVH_LOCAL_ONLY", {}, "kimi",
                                runtime_id="synthetic-" + revision, engine="vllm", gateway="loopback",
                                source_targets=({"repo": "novitalabs/vllm-int", "commit": revision,
                                                 "worktree": "isolated-archive"},))
        plan = create_plan(model=service.model_family, service=service, selectors=["group:thinking"],
                           max_requests=39, max_output_tokens=32967)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            report = run_plan(plan, service, max_requests=39, allow_opt_in=True)
        finally:
            server.shutdown()
            thread.join(timeout=3)
            del os.environ["KVH_LOCAL_ONLY"]

    directory = Path(report["run_dir"])
    if len(events) != report["actual_requests"] or len(events) != plan["request_budget"]:
        raise SystemExit("incomplete loopback test")
    saved = read_run(directory)
    gateway = save("gateway.json", import_fusion(saved, save("attempts.json", {"records": events}), "x-trace-id"))
    todo = import_engine(saved, gateway, None)
    capture = save("capture.json", {
        "schema_version": 1, "kind": "engine_capture", "source": "loopback", "runtime_id": service.runtime_id,
        "revision": revision, "plan_sha256": plan["plan_sha256"], "report_sha256": saved.report_sha256,
        "records": [captures[r["trace_id"]] for r in reversed(todo["records"])]})
    bound = import_engine(saved, gateway, capture, "local")
    engine = save("engine.json", bound)
    verified = verify_thinking(directory, engine=engine, gateway=gateway)
    doc = review(saved, gateway, save("thinking.json", verified), "local", engine=engine)
    save("review.json", doc)
    (out / "review.md").write_text(markdown(doc), encoding="utf-8")
    return {"source": "loopback", "run_dir": str(directory), "requests": len(events),
            "matched": bound["matched"], "missing_fields": bound["missing_fields"],
            "wire_status": report["status"], "items": {r["id"]: r["status"] for r in verified["items"]}}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--adapter", type=Path, required=True)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    os.umask(0o077)
    with contract_reads():
        print(json_text(exercise(args.adapter.resolve(), args.revision, args.out.resolve())))
