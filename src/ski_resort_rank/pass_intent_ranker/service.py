"""Public service facade for pass_intent_ranker."""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from ..lift_capacity_fence.contracts import ResortTelemetry
from ..slope_feature_mixer.contracts import ResortFeatureFrame, SkiQueryContext
from .contracts import FineRankOutcome
from .intent_scorer import (
    evaluate_fine_rank_slate,
    logsumexp_stable,
    sigmoid_calibrated,
    softmax_stable,
)


class PassIntentRankerService:
    """Computes batch-invariant fine-ranking logits, IPS adjustments, and OOD rejection."""

    def __init__(self, policy_cfg: dict[str, Any] | None = None) -> None:
        cfg = policy_cfg or {}
        self.temperature = float(cfg.get("temperature", 1.25))
        self.min_raw_logit = float(cfg.get("min_raw_logit", 0.45))
        self.max_free_energy = float(cfg.get("max_free_energy", -0.35))
        self.propensity_decay = float(cfg.get("propensity_decay", 0.75))
        self.min_propensity = float(cfg.get("min_propensity", 0.10))

    def rank(
        self,
        frames: Sequence[ResortFeatureFrame],
        resorts_by_id: Mapping[str, ResortTelemetry],
        ctx: SkiQueryContext,
    ) -> FineRankOutcome:
        status_code, decision_label, max_logit, free_energy, candidates = evaluate_fine_rank_slate(
            frames=frames,
            resorts_by_id=resorts_by_id,
            ctx=ctx,
            temperature=self.temperature,
            min_raw_logit=self.min_raw_logit,
            max_free_energy=self.max_free_energy,
            propensity_decay=self.propensity_decay,
            min_propensity=self.min_propensity,
        )
        return FineRankOutcome(
            status_code=status_code,
            decision_label=decision_label,
            max_raw_logit=max_logit,
            free_energy=free_energy,
            candidates=tuple(candidates),
        )

    @staticmethod
    def safe_logsumexp(logits: Sequence[float]) -> float:
        return logsumexp_stable(logits)

    @staticmethod
    def safe_softmax(logits: Sequence[float], temperature: float = 1.0) -> list[float]:
        return softmax_stable(logits, temperature=temperature)

    @staticmethod
    def calibrate_single_logit(logit: float, temperature: float = 1.25) -> float:
        return sigmoid_calibrated(logit, temperature=temperature)
