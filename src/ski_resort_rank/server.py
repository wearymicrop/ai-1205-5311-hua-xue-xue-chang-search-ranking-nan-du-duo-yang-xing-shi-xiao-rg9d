"""Standard-library ThreadingHTTPServer API for ski_resort_rank."""

from __future__ import annotations

import argparse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from .cli import SkiRankPipelineRunner, locate_runtime_files
from .core import ContributionReconciliationError, QuotaVersionConflict
from .slope_feature_mixer import SkiQueryContext

API_ENDPOINTS: tuple[dict[str, str], ...] = (
    {"method": "GET", "path": "/healthz", "owner": "system", "desc": "WAL status and active quota/lift versions"},
    {"method": "GET", "path": "/routes", "owner": "system", "desc": "List HTTP JSON endpoints"},
    {"method": "POST", "path": "/api/v1/features/mix", "owner": "slope_feature_mixer", "desc": "Extract batch-invariant features + OOD check"},
    {"method": "POST", "path": "/api/v1/rank/intent", "owner": "pass_intent_ranker", "desc": "Fine-rank resorts with IPS and free-energy OOD gate"},
    {"method": "POST", "path": "/api/v1/snowpack/decay", "owner": "snowpack_decay_eval", "desc": "Compute melt exponential decay and night urgency"},
    {"method": "POST", "path": "/api/v1/rank/execute", "owner": "pipeline", "desc": "Execute full M1..M7 ski ranking and persist WAL audit"},
    {"method": "GET", "path": "/api/v1/quotas/active", "owner": "resort_slot_ledger", "desc": "Fetch active tier quota shares and largest-remainder plan"},
    {"method": "POST", "path": "/api/v1/quotas/publish", "owner": "resort_slot_ledger", "desc": "Update quota policy with optimistic lock (409 on stale)"},
    {"method": "POST", "path": "/api/v1/lifts/publish", "owner": "lift_capacity_fence", "desc": "Update lift safety fence rules with optimistic lock"},
    {"method": "GET", "path": "/api/v1/audit/entries", "owner": "ski_decision_audit", "desc": "Query persisted ski ranking audit logs"},
)


class SkiRankServer(ThreadingHTTPServer):
    """HTTP server binding a SkiRankPipelineRunner instance."""

    allow_reuse_address = True

    def __init__(self, addr: tuple[str, int], runner: SkiRankPipelineRunner) -> None:
        self.runner = runner
        super().__init__(addr, SkiRankHandler)


class SkiRankHandler(BaseHTTPRequestHandler):
    """Request handler dispatching GET/POST JSON routes."""

    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    @property
    def runner(self) -> SkiRankPipelineRunner:
        return self.server.runner  # type: ignore[attr-defined]

    def _reply(self, code: int, data: Any) -> None:
        encoded = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def _parse_body(self) -> dict[str, Any]:
        size = int(self.headers.get("Content-Length", "0"))
        if size <= 0:
            return {}
        return json.loads(self.rfile.read(size).decode("utf-8"))

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        if parsed.path == "/healthz":
            q = self.runner.slot_ledger.active_policy()
            lf = self.runner.lift_fence.current_snapshot()
            self._reply(
                HTTPStatus.OK,
                {
                    "status": "ok",
                    "service": "ski_resort_rank",
                    "wal_status": self.runner.db.wal_status(),
                    "quota_version": q.version,
                    "lift_version": lf.version,
                },
            )
            return

        if parsed.path == "/routes":
            self._reply(HTTPStatus.OK, {"routes": list(API_ENDPOINTS)})
            return

        if parsed.path == "/api/v1/quotas/active":
            qs = parse_qs(parsed.query)
            slots = int(qs.get("top_k", ["6"])[0])
            snap = self.runner.slot_ledger.active_policy()
            plan = self.runner.slot_ledger.compute_quotas(slots, snap)
            self._reply(HTTPStatus.OK, {"policy": snap.to_dict(), "plan": plan.to_dict()})
            return

        if parsed.path == "/api/v1/audit/entries":
            qs = parse_qs(parsed.query)
            req_id = qs.get("request_id", [None])[0]
            limit = int(qs.get("limit", ["50"])[0])
            recs = self.runner.audit_svc.fetch_history(request_id=req_id, limit=limit)
            self._reply(HTTPStatus.OK, {"count": len(recs), "entries": [r.to_dict() for r in recs]})
            return

        self._reply(HTTPStatus.NOT_FOUND, {"error": "NOT_FOUND", "path": parsed.path})

    def do_POST(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        try:
            body = self._parse_body()
        except (ValueError, UnicodeDecodeError) as exc:
            self._reply(HTTPStatus.BAD_REQUEST, {"error": "BAD_JSON", "detail": str(exc)})
            return

        if parsed.path == "/api/v1/features/mix":
            snap = self.runner.lift_fence.current_snapshot()
            ctx = SkiQueryContext(
                pass_intent=str(body.get("pass_intent", "LOCAL_DAY")),
                skill_tier=str(body.get("skill_tier", "BLUE")),
                season_month=int(body.get("season_month", 12)),
                night_preference=bool(body.get("night_preference", False)),
            )
            batch = self.runner.feature_mixer.build_batch(snap.resorts, ctx)
            self._reply(HTTPStatus.OK, batch.to_dict())
            return

        if parsed.path == "/api/v1/rank/intent":
            snap = self.runner.lift_fence.current_snapshot()
            ctx = SkiQueryContext(
                pass_intent=str(body.get("pass_intent", "LOCAL_DAY")),
                skill_tier=str(body.get("skill_tier", "BLUE")),
                season_month=int(body.get("season_month", 12)),
                night_preference=bool(body.get("night_preference", False)),
            )
            batch = self.runner.feature_mixer.build_batch(snap.resorts, ctx)
            outcome = self.runner.intent_ranker.rank(batch.frames, {r.resort_id: r for r in snap.resorts}, ctx)
            self._reply(HTTPStatus.OK, outcome.to_dict())
            return

        if parsed.path == "/api/v1/snowpack/decay":
            decay, quality = self.runner.snowpack_eval.single_decay(
                ambient_temp_c=float(body.get("ambient_temp_c", -5.0)),
                hours_since_grooming=float(body.get("hours_since_grooming", 4.0)),
                fresh_snow_24h_cm=float(body.get("fresh_snow_24h_cm", 10.0)),
                snow_base_cm=float(body.get("snow_base_cm", 100.0)),
                groomed_ratio=float(body.get("groomed_ratio", 0.9)),
            )
            self._reply(HTTPStatus.OK, {"melt_decay_factor": decay, "snowpack_quality_score": quality})
            return

        if parsed.path == "/api/v1/rank/execute":
            try:
                res = self.runner.execute_ranking(
                    request_id=str(body.get("request_id", "HTTP-SKI-01")),
                    pass_intent=str(body.get("pass_intent", "LOCAL_DAY")),
                    skill_tier=str(body.get("skill_tier", "BLUE")),
                    season_month=int(body.get("season_month", 12)),
                    night_preference=bool(body.get("night_preference", False)),
                    top_k=int(body.get("top_k", 6)),
                    relevant_resorts=body.get("relevant_resorts", ()),
                    persist_audit=bool(body.get("persist_audit", True)),
                )
            except ContributionReconciliationError as err:
                self._reply(
                    HTTPStatus.CONFLICT,
                    {
                        "error": "CONTRIBUTION_RECONCILIATION_FAILED",
                        "request_id": err.request_id,
                        "mismatch_ids": list(err.mismatch_ids),
                    },
                )
                return
            self._reply(HTTPStatus.OK, res)
            return

        if parsed.path == "/api/v1/quotas/publish":
            try:
                snap = self.runner.slot_ledger.publish_policy(
                    expected_version=int(body["expected_version"]),
                    author=str(body.get("author", "http_api")),
                    tier_shares=body["tier_shares"],
                    decay_params=body.get("decay_params"),
                )
            except KeyError as exc:
                self._reply(HTTPStatus.BAD_REQUEST, {"error": "MISSING_FIELD", "field": str(exc)})
                return
            except QuotaVersionConflict as err:
                self._reply(
                    HTTPStatus.CONFLICT,
                    {"error": "QUOTA_VERSION_CONFLICT", "expected_version": err.expected_ver, "actual_version": err.actual_ver},
                )
                return
            self._reply(HTTPStatus.OK, snap.to_dict())
            return

        if parsed.path == "/api/v1/lifts/publish":
            try:
                snap = self.runner.lift_fence.publish_update(
                    expected_version=int(body["expected_version"]),
                    author=str(body.get("author", "http_api")),
                    lift_rules=body.get("lift_rules", []),
                )
            except KeyError as exc:
                self._reply(HTTPStatus.BAD_REQUEST, {"error": "MISSING_FIELD", "field": str(exc)})
                return
            except QuotaVersionConflict as err:
                self._reply(
                    HTTPStatus.CONFLICT,
                    {"error": "LIFT_VERSION_CONFLICT", "expected_version": err.expected_ver, "actual_version": err.actual_ver},
                )
                return
            self._reply(HTTPStatus.OK, {"version": snap.version, "checksum": snap.checksum})
            return

        self._reply(HTTPStatus.NOT_FOUND, {"error": "NOT_FOUND", "path": parsed.path})


def build_http_server(
    host: str,
    port: int,
    db_path: str | Path,
    policy_path: str | Path,
    seed_path: str | Path,
) -> SkiRankServer:
    runner = SkiRankPipelineRunner(db_path, policy_path, seed_path)
    return SkiRankServer((host, port), runner)


def start_http_server(
    host: str = "127.0.0.1",
    port: int = 18411,
    db_path: str | Path | None = None,
    policy_path: str | Path | None = None,
    seed_path: str | Path | None = None,
) -> None:
    db_f, pol_f, seed_f = locate_runtime_files(
        str(db_path) if db_path else None,
        str(policy_path) if policy_path else None,
        str(seed_path) if seed_path else None,
    )
    httpd = build_http_server(host, port, db_f, pol_f, seed_f)
    try:
        httpd.serve_forever()
    finally:
        httpd.server_close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Start ski_resort_rank HTTP server")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=18411)
    parser.add_argument("--db")
    parser.add_argument("--policy")
    parser.add_argument("--seed")
    args = parser.parse_args(argv)
    start_http_server(args.host, args.port, args.db, args.policy, args.seed)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
