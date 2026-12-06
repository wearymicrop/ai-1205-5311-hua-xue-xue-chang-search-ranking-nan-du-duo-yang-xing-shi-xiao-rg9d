"""SQLite WAL decision audit repository, Shannon tier entropy, and atomic JSON dump."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any, Sequence

from ..core import ContributionReconciliationError, ResortStateDB, hash_canonical_json, safe_replace_json, utc_now_iso
from ..piste_tier_diversify.contracts import DiversifiedSlate
from .contracts import DecisionAuditRecord, RankingQualityMetrics, SlateReplayCheck


def _clamp01(value: float) -> float:
    return min(1.0, max(0.0, float(value)))


# Tolerance absorbs the 6-decimal rounding applied by DiversifiedRankItem.to_dict().
_RECON_TOLERANCE = 1e-5


def reconcile_contributions(slate: DiversifiedSlate) -> tuple[bool, tuple[str, ...]]:
    """Reconcile each resort's fused score against its two audited contributions.

    rerank_score = base_utility + night_urgency_contribution - congestion_contribution.
    A resort whose decomposition does not add up is flagged and blocks publication.
    """
    mismatches: list[str] = []
    for item in slate.items:
        if item.base_utility is None:
            continue
        expected = item.base_utility + item.night_urgency_contribution - item.congestion_contribution
        if abs(expected - item.rerank_score) > _RECON_TOLERANCE * max(1.0, abs(item.rerank_score)):
            mismatches.append(item.resort_id)
    return (not mismatches), tuple(mismatches)


def reconcile_ranked_dicts(ranked_items: Sequence[dict[str, Any]]) -> tuple[bool, tuple[str, ...]]:
    """Reconcile persisted (rounded) ranked item dicts against their contribution fields."""
    mismatches: list[str] = []
    for item in ranked_items:
        base = item.get("base_utility")
        if base is None:
            continue
        night = float(item.get("night_urgency_contribution", 0.0))
        congestion = float(item.get("congestion_contribution", 0.0))
        expected = float(base) + night - congestion
        score = float(item.get("rerank_score", 0.0))
        if abs(expected - score) > _RECON_TOLERANCE * max(1.0, abs(score)):
            mismatches.append(str(item.get("resort_id", "")))
    return (not mismatches), tuple(mismatches)


def calculate_ranking_metrics(
    slate: DiversifiedSlate,
    rejected_count: int,
    relevant_resorts: Sequence[str],
) -> RankingQualityMetrics:
    """Compute tier entropy, NDCG@K, and HitRate@K safely when relevant_resorts is empty."""
    selected_ids = [item.resort_id for item in slate.items]
    n_sel = len(selected_ids)
    if n_sel == 0:
        entropy = 0.0
    else:
        entropy = 0.0
        for count in slate.actual_tier_counts.values():
            if count > 0:
                p = count / n_sel
                entropy -= p * math.log2(p)

    rel_set = {r for r in relevant_resorts if r}
    if not rel_set:
        return RankingQualityMetrics(
            relevance_status="NO_POSITIVE_RELEVANCE",
            ndcg_at_k=None,
            hit_rate_at_k=None,
            tier_entropy=entropy,
            selected_count=n_sel,
            rejected_count=rejected_count,
        )

    hits = sum(1 for rid in selected_ids if rid in rel_set)
    hit_rate = hits / len(rel_set)
    dcg = sum(1.0 / math.log2(idx + 2.0) for idx, rid in enumerate(selected_ids) if rid in rel_set)
    ideal_len = min(len(rel_set), max(1, n_sel))
    idcg = sum(1.0 / math.log2(idx + 2.0) for idx in range(ideal_len))
    ndcg = (dcg / idcg) if idcg > 0.0 else 0.0

    return RankingQualityMetrics(
        relevance_status="OK",
        ndcg_at_k=ndcg,
        hit_rate_at_k=hit_rate,
        tier_entropy=entropy,
        selected_count=n_sel,
        rejected_count=rejected_count,
    )


def compute_slate_hash(slate: DiversifiedSlate, rejected_resorts: Sequence[dict[str, Any]]) -> str:
    payload = {
        "status_code": slate.status_code,
        "ranked_ids": [item.resort_id for item in slate.items],
        "tier_counts": slate.actual_tier_counts,
        "rejected_ids": sorted(str(r.get("resort_id", "")) for r in rejected_resorts),
    }
    return hash_canonical_json(payload)


class SkiAuditLedgerStore:
    """Persists ski resort ranking slates and conservation verification in SQLite WAL."""

    def __init__(self, db: ResortStateDB) -> None:
        self.db = db

    def write_entry(
        self,
        request_id: str,
        quota_version: int,
        lift_version: int,
        pass_intent: str,
        skill_tier: str,
        slate: DiversifiedSlate,
        rejected_resorts: Sequence[dict[str, Any]],
        relevant_resorts: Sequence[str] = (),
    ) -> DecisionAuditRecord:
        metrics = calculate_ranking_metrics(slate, len(rejected_resorts), relevant_resorts)
        ranked_dicts = tuple(item.to_dict() for item in slate.items)
        rejected_tuple = tuple(dict(r) for r in rejected_resorts)
        decision_hash = compute_slate_hash(slate, rejected_tuple)
        now = utc_now_iso()
        reconciliation_ok, mismatch_ids = reconcile_ranked_dicts(ranked_dicts)
        if not reconciliation_ok:
            # Per-resort contributions do not add up: refuse to publish the slate.
            raise ContributionReconciliationError(request_id, mismatch_ids)

        with self.db.run_locked_transaction() as conn:
            cur = conn.execute(
                """
                INSERT INTO ski_decision_audit_log (
                    request_id, quota_version, lift_version, pass_intent, skill_tier,
                    status_code, ranked_json, rejected_json, conservation_ok,
                    metrics_json, decision_hash, created_at_utc,
                    contribution_ok, contribution_mismatch_json
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    request_id,
                    quota_version,
                    lift_version,
                    pass_intent.upper(),
                    skill_tier.upper(),
                    slate.status_code,
                    json.dumps(list(ranked_dicts), ensure_ascii=False, sort_keys=True),
                    json.dumps(list(rejected_tuple), ensure_ascii=False, sort_keys=True),
                    1 if slate.quota_conservation_ok else 0,
                    json.dumps(metrics.to_dict(), ensure_ascii=False, sort_keys=True),
                    decision_hash,
                    now,
                    1 if reconciliation_ok else 0,
                    json.dumps(list(mismatch_ids), ensure_ascii=False),
                ),
            )
            audit_id = int(cur.lastrowid)

        return DecisionAuditRecord(
            audit_id=audit_id,
            request_id=request_id,
            quota_version=quota_version,
            lift_version=lift_version,
            pass_intent=pass_intent.upper(),
            skill_tier=skill_tier.upper(),
            status_code=slate.status_code,
            ranked_items=ranked_dicts,
            rejected_resorts=rejected_tuple,
            conservation_ok=slate.quota_conservation_ok,
            contribution_reconciliation_ok=reconciliation_ok,
            contribution_mismatch_ids=mismatch_ids,
            metrics=metrics,
            decision_hash=decision_hash,
            created_at_utc=now,
        )

    def read_entries(self, request_id: str | None = None, limit: int = 50) -> list[DecisionAuditRecord]:
        sql_where = "WHERE request_id = ?" if request_id else ""
        params: list[Any] = [request_id] if request_id else []
        params.append(max(1, int(limit)))
        with self.db.read_session() as conn:
            rows = conn.execute(
                f"""
                SELECT audit_id, request_id, quota_version, lift_version, pass_intent, skill_tier,
                       status_code, ranked_json, rejected_json, conservation_ok,
                       metrics_json, decision_hash, created_at_utc,
                       contribution_ok, contribution_mismatch_json
                FROM ski_decision_audit_log
                {sql_where}
                ORDER BY audit_id DESC
                LIMIT ?;
                """,
                tuple(params),
            ).fetchall()

        records: list[DecisionAuditRecord] = []
        for row in rows:
            m = json.loads(row["metrics_json"])
            metrics = RankingQualityMetrics(
                relevance_status=str(m["relevance_status"]),
                ndcg_at_k=m["ndcg_at_k"],
                hit_rate_at_k=m["hit_rate_at_k"],
                tier_entropy=float(m["tier_entropy"]),
                selected_count=int(m["selected_count"]),
                rejected_count=int(m["rejected_count"]),
            )
            records.append(
                DecisionAuditRecord(
                    audit_id=int(row["audit_id"]),
                    request_id=str(row["request_id"]),
                    quota_version=int(row["quota_version"]),
                    lift_version=int(row["lift_version"]),
                    pass_intent=str(row["pass_intent"]),
                    skill_tier=str(row["skill_tier"]),
                    status_code=str(row["status_code"]),
                    ranked_items=tuple(json.loads(row["ranked_json"])),
                    rejected_resorts=tuple(json.loads(row["rejected_json"])),
                    conservation_ok=bool(row["conservation_ok"]),
                    contribution_reconciliation_ok=bool(row["contribution_ok"]),
                    contribution_mismatch_ids=tuple(str(x) for x in json.loads(row["contribution_mismatch_json"])),
                    metrics=metrics,
                    decision_hash=str(row["decision_hash"]),
                    created_at_utc=str(row["created_at_utc"]),
                )
            )
        return records

    @staticmethod
    def verify_replay(
        recorded: DecisionAuditRecord,
        replayed_slate: DiversifiedSlate,
        replayed_rejected: Sequence[dict[str, Any]],
    ) -> SlateReplayCheck:
        rep_hash = compute_slate_hash(replayed_slate, replayed_rejected)
        rec_ids = tuple(str(item["resort_id"]) for item in recorded.ranked_items)
        rep_ids = tuple(item.resort_id for item in replayed_slate.items)
        return SlateReplayCheck(
            request_id=recorded.request_id,
            recorded_quota_version=recorded.quota_version,
            replay_quota_version=replayed_slate.quota_version,
            hash_identical=(recorded.decision_hash == rep_hash),
            recorded_ids=rec_ids,
            replay_ids=rep_ids,
        )

    @staticmethod
    def dump_atomic(records: Sequence[DecisionAuditRecord], dest_path: str | Path) -> Path:
        return safe_replace_json(
            dest_path,
            {
                "record_count": len(records),
                "records": [r.to_dict() for r in records],
            },
        )
