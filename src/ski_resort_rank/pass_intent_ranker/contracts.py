"""Data contracts for ski pass intent fine-ranking and calibrated OOD rejection."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class FineRankCandidate:
    """Fine-ranked ski resort candidate with calibrated score and IPS adjustment."""

    resort_id: str
    raw_logit: float
    calibrated_score: float
    ips_weight: float
    ips_adjusted_ctr: float
    slate_probability: float
    ood_rejected: bool
    ood_reason: str
    rank: int

    def to_dict(self) -> dict[str, object]:
        return {
            "resort_id": self.resort_id,
            "raw_logit": round(self.raw_logit, 6),
            "calibrated_score": round(self.calibrated_score, 6),
            "ips_weight": round(self.ips_weight, 6),
            "ips_adjusted_ctr": round(self.ips_adjusted_ctr, 6),
            "slate_probability": round(self.slate_probability, 6),
            "ood_rejected": self.ood_rejected,
            "ood_reason": self.ood_reason,
            "rank": self.rank,
        }


@dataclass(frozen=True)
class FineRankOutcome:
    """Fine-ranking slate outcome including free-energy OOD check."""

    status_code: str
    decision_label: str
    max_raw_logit: float
    free_energy: float
    candidates: tuple[FineRankCandidate, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, object]:
        return {
            "status_code": self.status_code,
            "decision_label": self.decision_label,
            "max_raw_logit": round(self.max_raw_logit, 6),
            "free_energy": round(self.free_energy, 6),
            "candidates": [c.to_dict() for c in self.candidates],
        }
