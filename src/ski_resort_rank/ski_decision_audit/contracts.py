"""Data contracts for ski resort decision auditing and conservation checks."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class RankingQualityMetrics:
    """Safe offline/online ranking and diversity metrics under empty-relevance edge cases."""

    relevance_status: str
    ndcg_at_k: float | None
    hit_rate_at_k: float | None
    tier_entropy: float
    selected_count: int
    rejected_count: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "relevance_status": self.relevance_status,
            "ndcg_at_k": None if self.ndcg_at_k is None else round(self.ndcg_at_k, 6),
            "hit_rate_at_k": None if self.hit_rate_at_k is None else round(self.hit_rate_at_k, 6),
            "tier_entropy": round(self.tier_entropy, 6),
            "selected_count": self.selected_count,
            "rejected_count": self.rejected_count,
        }


@dataclass(frozen=True)
class DecisionAuditRecord:
    """Persisted WAL audit entry for a ski resort ranking execution."""

    audit_id: int
    request_id: str
    quota_version: int
    lift_version: int
    pass_intent: str
    skill_tier: str
    status_code: str
    ranked_items: tuple[dict[str, Any], ...]
    rejected_resorts: tuple[dict[str, Any], ...]
    conservation_ok: bool
    metrics: RankingQualityMetrics
    decision_hash: str
    created_at_utc: str
    contribution_reconciliation_ok: bool = True
    contribution_mismatch_ids: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "audit_id": self.audit_id,
            "request_id": self.request_id,
            "quota_version": self.quota_version,
            "lift_version": self.lift_version,
            "pass_intent": self.pass_intent,
            "skill_tier": self.skill_tier,
            "status_code": self.status_code,
            "ranked_items": list(self.ranked_items),
            "rejected_resorts": list(self.rejected_resorts),
            "conservation_ok": self.conservation_ok,
            "contribution_reconciliation_ok": self.contribution_reconciliation_ok,
            "contribution_mismatch_ids": list(self.contribution_mismatch_ids),
            "metrics": self.metrics.to_dict(),
            "decision_hash": self.decision_hash,
            "created_at_utc": self.created_at_utc,
        }


@dataclass(frozen=True)
class SlateReplayCheck:
    """Deterministic replay verification comparing recorded and re-executed slates."""

    request_id: str
    recorded_quota_version: int
    replay_quota_version: int
    hash_identical: bool
    recorded_ids: tuple[str, ...]
    replay_ids: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "request_id": self.request_id,
            "recorded_quota_version": self.recorded_quota_version,
            "replay_quota_version": self.replay_quota_version,
            "hash_identical": self.hash_identical,
            "recorded_ids": list(self.recorded_ids),
            "replay_ids": list(self.replay_ids),
        }
