"""Data contracts for snowpack temperature-melt decay and night urgency evaluation."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class DecayScoredResort:
    """Resort scored after applying temperature-melt decay and lift safety fence."""

    resort_id: str
    dominant_tier: str
    region: str
    lift_eligible: bool
    lift_primary_rule: str
    melt_decay_factor: float
    night_urgency_boost: float
    snowpack_quality_score: float
    combined_utility: float
    ips_weight: float
    # Carried through from lift_capacity_fence + telemetry so the final reranker can
    # fuse night urgency and lift congestion instead of silently dropping them.
    capacity_penalty: float = 0.0
    open_lift_ratio: float = 1.0
    queue_wait_min: int = 0
    night_urgency_norm: float = 0.0

    def to_dict(self) -> dict[str, object]:
        return {
            "resort_id": self.resort_id,
            "dominant_tier": self.dominant_tier,
            "region": self.region,
            "lift_eligible": self.lift_eligible,
            "lift_primary_rule": self.lift_primary_rule,
            "melt_decay_factor": round(self.melt_decay_factor, 6),
            "night_urgency_boost": round(self.night_urgency_boost, 6),
            "night_urgency_norm": round(self.night_urgency_norm, 6),
            "snowpack_quality_score": round(self.snowpack_quality_score, 6),
            "combined_utility": round(self.combined_utility, 6),
            "ips_weight": round(self.ips_weight, 6),
            "capacity_penalty": round(self.capacity_penalty, 6),
            "open_lift_ratio": round(self.open_lift_ratio, 6),
            "queue_wait_min": self.queue_wait_min,
        }


@dataclass(frozen=True)
class SnowpackEvalBatch:
    """Batch evaluation output from snowpack_decay_eval."""

    status_code: str
    quota_version: int
    lift_version: int
    eligible_resorts: tuple[DecayScoredResort, ...] = field(default_factory=tuple)
    closed_resorts: tuple[dict[str, object], ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, object]:
        return {
            "status_code": self.status_code,
            "quota_version": self.quota_version,
            "lift_version": self.lift_version,
            "eligible_count": len(self.eligible_resorts),
            "closed_count": len(self.closed_resorts),
            "eligible_resorts": [r.to_dict() for r in self.eligible_resorts],
            "closed_resorts": list(self.closed_resorts),
        }
