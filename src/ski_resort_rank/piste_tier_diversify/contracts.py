"""Data contracts for piste difficulty quota-constrained diversity reranking."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class DiversifiedRankItem:
    """Final reranked ski resort entry with difficulty tier slot assignment."""

    final_rank: int
    resort_id: str
    dominant_tier: str
    region: str
    rerank_score: float
    quantile_intent: float
    quantile_snowpack: float
    quota_satisfied: bool
    # Per-resort contribution decomposition so audits can reconcile each resort's
    # final score against its base utility, night-urgency uplift and congestion discount.
    base_utility: float | None = None
    night_urgency_contribution: float = 0.0
    congestion_contribution: float = 0.0
    congestion_norm: float = 0.0
    congestion_impeded: bool = False

    def to_dict(self) -> dict[str, object]:
        return {
            "final_rank": self.final_rank,
            "resort_id": self.resort_id,
            "dominant_tier": self.dominant_tier,
            "region": self.region,
            "rerank_score": round(self.rerank_score, 6),
            "quantile_intent": round(self.quantile_intent, 6),
            "quantile_snowpack": round(self.quantile_snowpack, 6),
            "quota_satisfied": self.quota_satisfied,
            "base_utility": None if self.base_utility is None else round(self.base_utility, 6),
            "night_urgency_contribution": round(self.night_urgency_contribution, 6),
            "congestion_contribution": round(self.congestion_contribution, 6),
            "congestion_norm": round(self.congestion_norm, 6),
            "congestion_impeded": self.congestion_impeded,
        }


@dataclass(frozen=True)
class DiversifiedSlate:
    """Final diversified resort ranking output and tier quota reconciliation."""

    status_code: str
    quota_version: int
    requested_top_k: int
    target_quotas: dict[str, int]
    actual_tier_counts: dict[str, int]
    quota_conservation_ok: bool
    items: tuple[DiversifiedRankItem, ...] = field(default_factory=tuple)
    contribution_reconciliation_ok: bool = True
    contribution_mismatch_ids: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, object]:
        return {
            "status_code": self.status_code,
            "quota_version": self.quota_version,
            "requested_top_k": self.requested_top_k,
            "target_quotas": dict(self.target_quotas),
            "actual_tier_counts": dict(self.actual_tier_counts),
            "quota_conservation_ok": self.quota_conservation_ok,
            "contribution_reconciliation_ok": self.contribution_reconciliation_ok,
            "contribution_mismatch_ids": list(self.contribution_mismatch_ids),
            "items": [item.to_dict() for item in self.items],
        }
