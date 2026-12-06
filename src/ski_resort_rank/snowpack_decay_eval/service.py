"""Public service facade for snowpack_decay_eval."""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from ..lift_capacity_fence.contracts import LiftSafetyDecision, ResortTelemetry
from ..pass_intent_ranker.contracts import FineRankCandidate
from ..resort_slot_ledger.contracts import QuotaPolicySnapshot
from ..slope_feature_mixer.contracts import SkiQueryContext
from .contracts import SnowpackEvalBatch
from .decay_model import compute_snowpack_melt_decay, evaluate_snowpack_batch


class SnowpackDecayEvalService:
    """Evaluates snowpack melt decay, night urgency, and lift closures."""

    def __init__(self, policy_cfg: dict[str, Any] | None = None) -> None:
        self.cfg = dict(policy_cfg or {})

    def evaluate(
        self,
        fine_candidates: Sequence[FineRankCandidate],
        resorts_by_id: Mapping[str, ResortTelemetry],
        lift_decisions: Mapping[str, LiftSafetyDecision],
        quota_policy: QuotaPolicySnapshot,
        lift_version: int,
        ctx: SkiQueryContext,
    ) -> SnowpackEvalBatch:
        status_code, eligible, closed = evaluate_snowpack_batch(
            fine_candidates=fine_candidates,
            resorts_by_id=resorts_by_id,
            lift_decisions=lift_decisions,
            quota_policy=quota_policy,
            ctx=ctx,
            defaults=self.cfg,
        )
        return SnowpackEvalBatch(
            status_code=status_code,
            quota_version=quota_policy.version,
            lift_version=lift_version,
            eligible_resorts=tuple(eligible),
            closed_resorts=tuple(closed),
        )

    def single_decay(
        self,
        ambient_temp_c: float,
        hours_since_grooming: float,
        fresh_snow_24h_cm: float = 0.0,
        snow_base_cm: float = 100.0,
        groomed_ratio: float = 0.9,
    ) -> tuple[float, float]:
        return compute_snowpack_melt_decay(
            ambient_temp_c=ambient_temp_c,
            hours_since_grooming=hours_since_grooming,
            fresh_snow_24h_cm=fresh_snow_24h_cm,
            snow_base_cm=snow_base_cm,
            groomed_ratio=groomed_ratio,
            melt_threshold_c=float(self.cfg.get("melt_threshold_c", 0.5)),
            melt_rate_per_deg_hour=float(self.cfg.get("melt_rate_per_deg_hour", 0.032)),
            fresh_snow_bonus_scale=float(self.cfg.get("fresh_snow_bonus_scale", 0.015)),
            min_exp_exponent=float(self.cfg.get("min_exp_exponent", -60.0)),
            max_exp_exponent=float(self.cfg.get("max_exp_exponent", 20.0)),
        )
