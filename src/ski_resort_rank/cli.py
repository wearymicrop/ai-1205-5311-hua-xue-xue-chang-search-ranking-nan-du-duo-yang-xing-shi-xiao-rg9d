"""Structured CLI entrypoint for ski_resort_rank."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
from typing import Any, Sequence

from .core import QuotaVersionConflict, ResortStateDB, read_json_doc
from .lift_capacity_fence import LiftCapacityFenceService, ResortTelemetry
from .pass_intent_ranker import PassIntentRankerService
from .piste_tier_diversify import DiversifiedSlate, PisteTierDiversifyService
from .resort_slot_ledger import ResortSlotLedgerService
from .ski_decision_audit import SkiDecisionAuditService
from .slope_feature_mixer import SkiQueryContext, SlopeFeatureMixerService
from .snowpack_decay_eval import SnowpackDecayEvalService


def project_base_dir() -> Path:
    return Path(__file__).resolve().parents[2]


def locate_runtime_files(
    db_arg: str | None = None,
    policy_arg: str | None = None,
    seed_arg: str | None = None,
) -> tuple[Path, Path, Path]:
    base = project_base_dir()
    db_file = Path(db_arg or os.environ.get("SKI_RANK_DB_PATH") or (base / "data/ski_resort_rank.db"))
    policy_file = Path(policy_arg or os.environ.get("SKI_RANK_POLICY_PATH") or (base / "configs/ski_rank_policy.json"))
    seed_file = Path(seed_arg or os.environ.get("SKI_RANK_SEED_PATH") or (base / "sample_data/resort_inventory_seed.json"))
    return db_file, policy_file, seed_file


class SkiRankPipelineRunner:
    """Orchestrates all 7 ski resort ranking subpackages over SQLite WAL."""

    def __init__(self, db_path: str | Path, policy_path: str | Path, seed_path: str | Path) -> None:
        self.db = ResortStateDB(db_path)
        self.policy_cfg = read_json_doc(policy_path) if Path(policy_path).is_file() else {}
        seed_doc = read_json_doc(seed_path)

        self.lift_fence = LiftCapacityFenceService(self.db, self.policy_cfg.get("lift_fence"))
        self.slot_ledger = ResortSlotLedgerService(self.db)
        self.feature_mixer = SlopeFeatureMixerService(self.policy_cfg.get("feature_mixer"))
        self.intent_ranker = PassIntentRankerService(self.policy_cfg.get("intent_ranker"))
        self.snowpack_eval = SnowpackDecayEvalService(self.policy_cfg.get("snowpack_decay"))
        self.diversifier = PisteTierDiversifyService(self.policy_cfg.get("piste_diversify"))
        self.audit_svc = SkiDecisionAuditService(self.db)

        default_shares = seed_doc.get(
            "tier_shares",
            self.policy_cfg.get("piste_diversify", {}).get(
                "tier_shares", {"GREEN": 0.25, "BLUE": 0.35, "BLACK": 0.25, "PARK": 0.15}
            ),
        )
        self.slot_ledger.bootstrap(
            tier_shares=default_shares,
            decay_params=self.policy_cfg.get("snowpack_decay", {}),
            initial_version=int(seed_doc.get("quota_version", 1)),
        )
        self.lift_fence.bootstrap(
            resorts=seed_doc.get("resorts", []),
            lift_rules=seed_doc.get("lift_rules", []),
            initial_version=int(seed_doc.get("lift_version", 1)),
        )

    def execute_ranking(
        self,
        request_id: str,
        pass_intent: str,
        skill_tier: str,
        season_month: int = 12,
        night_preference: bool = False,
        top_k: int = 6,
        custom_resorts: Sequence[dict[str, Any]] | None = None,
        relevant_resorts: Sequence[str] = (),
        persist_audit: bool = True,
    ) -> dict[str, Any]:
        quota_snap = self.slot_ledger.active_policy()
        lift_snap = self.lift_fence.current_snapshot()
        resorts = (
            tuple(ResortTelemetry.from_dict(r) for r in custom_resorts)
            if custom_resorts is not None
            else lift_snap.resorts
        )
        resorts_by_id = {r.resort_id: r for r in resorts}
        ctx = SkiQueryContext(
            pass_intent=pass_intent,
            skill_tier=skill_tier,
            season_month=season_month,
            night_preference=night_preference,
            top_k=top_k,
        )

        feat_batch = self.feature_mixer.build_batch(resorts, ctx)
        fine_outcome = self.intent_ranker.rank(feat_batch.frames, resorts_by_id, ctx)
        lift_decisions = self.lift_fence.evaluate_all(resorts, lift_snap, night_preference=night_preference)
        decay_batch = self.snowpack_eval.evaluate(
            fine_candidates=fine_outcome.candidates,
            resorts_by_id=resorts_by_id,
            lift_decisions=lift_decisions,
            quota_policy=quota_snap,
            lift_version=lift_snap.version,
            ctx=ctx,
        )

        intent_map = {c.resort_id: c.calibrated_score for c in fine_outcome.candidates}
        if decay_batch.eligible_resorts:
            slate = self.diversifier.diversify(
                eligible_resorts=decay_batch.eligible_resorts,
                intent_scores_by_id=intent_map,
                quota_policy=quota_snap,
                slot_ledger=self.slot_ledger,
                top_k=top_k,
            )
        else:
            slate = DiversifiedSlate(
                status_code=decay_batch.status_code if feat_batch.status_code == "OK" else feat_batch.status_code,
                quota_version=quota_snap.version,
                requested_top_k=top_k,
                target_quotas=self.slot_ledger.compute_quotas(0, quota_snap).quotas_by_tier,
                actual_tier_counts={},
                quota_conservation_ok=True,
                items=(),
            )

        rejected: list[dict[str, Any]] = [
            {"resort_id": rej["resort_id"], "reason": rej["reason"], "stage": "slope_feature_mixer"}
            for rej in feat_batch.ood_rejections
        ]
        for closed in decay_batch.closed_resorts:
            rejected.append(dict(closed))

        audit_entry = None
        if persist_audit:
            audit_entry = self.audit_svc.record(
                request_id=request_id,
                quota_version=quota_snap.version,
                lift_version=lift_snap.version,
                pass_intent=pass_intent,
                skill_tier=skill_tier,
                slate=slate,
                rejected_resorts=rejected,
                relevant_resorts=relevant_resorts,
            )

        return {
            "request_id": request_id,
            "quota_version": quota_snap.version,
            "lift_version": lift_snap.version,
            "features": feat_batch.to_dict(),
            "fine_rank": fine_outcome.to_dict(),
            "snowpack": decay_batch.to_dict(),
            "final_slate": slate.to_dict(),
            "rejected_resorts": rejected,
            "audit": audit_entry.to_dict() if audit_entry else None,
        }

    def run_scenario_file(self, scenario_path: Path) -> dict[str, Any]:
        cases = read_json_doc(scenario_path)
        outputs = []
        for c in cases:
            outputs.append(
                self.execute_ranking(
                    request_id=str(c["request_id"]),
                    pass_intent=str(c["pass_intent"]),
                    skill_tier=str(c["skill_tier"]),
                    season_month=int(c.get("season_month", 12)),
                    night_preference=bool(c.get("night_preference", False)),
                    top_k=int(c.get("top_k", 6)),
                    custom_resorts=c.get("custom_resorts"),
                    relevant_resorts=c.get("relevant_resorts", ()),
                    persist_audit=True,
                )
            )
        return {
            "scenario": scenario_path.name,
            "wal_status": self.db.wal_status(),
            "quota_version": self.slot_ledger.active_policy().version,
            "lift_version": self.lift_fence.current_snapshot().version,
            "case_count": len(outputs),
            "cases": outputs,
        }


def build_cli_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Ski resort ranking & piste quota CLI")
    parser.add_argument("--db", help="SQLite WAL path")
    parser.add_argument("--policy", help="Policy config JSON path")
    parser.add_argument("--seed", help="Resort seed JSON path")

    sub = parser.add_subparsers(dest="subcmd", required=True)
    sub.add_parser("demo", help="Run normal ski resort ranking scenarios")
    sub.add_parser("degraded", help="Run degraded OOD season/elevation & empty-pool scenarios")

    p_rank = sub.add_parser("rank", help="Rank resorts for a skier pass & skill tier")
    p_rank.add_argument("--request-id", default="CLI-SKI-01")
    p_rank.add_argument("--pass-intent", default="LOCAL_DAY")
    p_rank.add_argument("--skill-tier", default="BLUE")
    p_rank.add_argument("--month", type=int, default=12)
    p_rank.add_argument("--night", action="store_true")
    p_rank.add_argument("--top-k", type=int, default=6)

    p_pub = sub.add_parser("publish-quota", help="Optimistically publish new tier quota shares")
    p_pub.add_argument("--input", required=True)
    p_pub.add_argument("--expected-version", type=int, required=True)
    p_pub.add_argument("--author", default="ski_ops")

    p_dump = sub.add_parser("audit-dump", help="Dump ski audit records and optionally export JSON")
    p_dump.add_argument("--request-id")
    p_dump.add_argument("--limit", type=int, default=50)
    p_dump.add_argument("--export")

    p_srv = sub.add_parser("serve", help="Start HTTP server")
    p_srv.add_argument("--host", default="127.0.0.1")
    p_srv.add_argument("--port", type=int, default=18411)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_cli_parser().parse_args(argv)
    db_file, policy_file, seed_file = locate_runtime_files(args.db, args.policy, args.seed)
    if args.subcmd == "serve":
        from .server import start_http_server

        start_http_server(args.host, args.port, db_file, policy_file, seed_file)
        return 0

    runner = SkiRankPipelineRunner(db_file, policy_file, seed_file)
    base = project_base_dir()
    if args.subcmd == "demo":
        out = runner.run_scenario_file(base / "sample_data/ski_queries_normal.json")
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0
    if args.subcmd == "degraded":
        out = runner.run_scenario_file(base / "sample_data/ski_queries_degraded.json")
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0
    if args.subcmd == "rank":
        out = runner.execute_ranking(
            request_id=args.request_id,
            pass_intent=args.pass_intent,
            skill_tier=args.skill_tier,
            season_month=args.month,
            night_preference=args.night,
            top_k=args.top_k,
        )
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0
    if args.subcmd == "publish-quota":
        doc = read_json_doc(args.input)
        try:
            snap = runner.slot_ledger.publish_policy(
                expected_version=int(args.expected_version),
                author=args.author,
                tier_shares=doc["tier_shares"],
                decay_params=doc.get("decay_params"),
            )
        except QuotaVersionConflict as err:
            print(
                json.dumps(
                    {
                        "error": "QUOTA_VERSION_CONFLICT",
                        "expected_version": err.expected_ver,
                        "actual_version": err.actual_ver,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 2
        print(json.dumps(snap.to_dict(), ensure_ascii=False, indent=2))
        return 0
    if args.subcmd == "audit-dump":
        recs = runner.audit_svc.fetch_history(request_id=args.request_id, limit=args.limit)
        res: dict[str, Any] = {"count": len(recs), "records": [r.to_dict() for r in recs]}
        if args.export:
            res["exported_to"] = str(runner.audit_svc.export_atomic(recs, args.export))
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
