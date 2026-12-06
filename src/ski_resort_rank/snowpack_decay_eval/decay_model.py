"""Underflow-clamped snowpack melt exponential decay and night-session urgency scoring."""

from __future__ import annotations

import math
from typing import Any, Mapping, Sequence

from ..lift_capacity_fence.contracts import LiftSafetyDecision, ResortTelemetry
from ..pass_intent_ranker.contracts import FineRankCandidate
from ..resort_slot_ledger.contracts import QuotaPolicySnapshot
from ..slope_feature_mixer.contracts import SkiQueryContext
from .contracts import DecayScoredResort


def clamped_exp(exponent: float, min_exp: float = -60.0, max_exp: float = 20.0) -> float:
    """Compute math.exp safely bounded to prevent underflow-to-zero collapse or overflow."""
    bounded = max(min_exp, min(max_exp, float(exponent)))
    return math.exp(bounded)


def compute_snowpack_melt_decay(
    ambient_temp_c: float,
    hours_since_grooming: float,
    fresh_snow_24h_cm: float,
    snow_base_cm: float,
    groomed_ratio: float,
    melt_threshold_c: float = 0.5,
    melt_rate_per_deg_hour: float = 0.032,
    fresh_snow_bonus_scale: float = 0.015,
    min_exp_exponent: float = -60.0,
    max_exp_exponent: float = 20.0,
) -> tuple[float, float]:
    """Model above-freezing snowpack melt decay with underflow clamp and fresh powder uplift."""
    excess_temp = max(0.0, float(ambient_temp_c) - float(melt_threshold_c))
    hours = max(0.0, float(hours_since_grooming))
    melt_exponent = -float(melt_rate_per_deg_hour) * excess_temp * hours
    decay_factor = clamped_exp(melt_exponent, min_exp=min_exp_exponent, max_exp=max_exp_exponent)

    base_depth_score = min(1.0, max(0.0, float(snow_base_cm)) / 180.0)
    fresh_bonus = min(0.45, max(0.0, float(fresh_snow_24h_cm)) * float(fresh_snow_bonus_scale))
    groom_score = min(1.0, max(0.0, float(groomed_ratio)))
    quality = (0.45 * base_depth_score + 0.35 * groom_score + 0.20 + fresh_bonus) * decay_factor
    return decay_factor, quality


def compute_night_urgency_boost(
    resort: ResortTelemetry,
    night_preference: bool,
    window_hours: float = 3.5,
    max_boost: float = 0.42,
    min_exp_exponent: float = -60.0,
    max_exp_exponent: float = 20.0,
) -> float:
    """Boost floodlit resorts approaching night-session closing within an active window."""
    if not night_preference or not resort.night_session_open or resort.hours_to_night_close <= 0.05:
        return 0.0
    if resort.hours_to_night_close > window_hours:
        return 0.05 * max_boost
    ratio = max(0.0, resort.hours_to_night_close / max(0.25, window_hours))
    return max_boost * clamped_exp(-0.8 * ratio, min_exp=min_exp_exponent, max_exp=max_exp_exponent)


def evaluate_snowpack_batch(
    fine_candidates: Sequence[FineRankCandidate],
    resorts_by_id: Mapping[str, ResortTelemetry],
    lift_decisions: Mapping[str, LiftSafetyDecision],
    quota_policy: QuotaPolicySnapshot,
    ctx: SkiQueryContext,
    defaults: dict[str, Any],
) -> tuple[str, list[DecayScoredResort], list[dict[str, object]]]:
    """Score fine-ranked resorts under versioned melt decay, night urgency, and lift fence."""
    if not fine_candidates:
        return "EMPTY_FINE_CANDIDATES", [], []

    params = {**defaults, **quota_policy.decay_params}
    melt_thresh = float(params.get("melt_threshold_c", 0.5))
    melt_rate = float(params.get("melt_rate_per_deg_hour", 0.032))
    fresh_scale = float(params.get("fresh_snow_bonus_scale", 0.015))
    min_exp = float(params.get("min_exp_exponent", -60.0))
    max_exp = float(params.get("max_exp_exponent", 20.0))
    night_win = float(params.get("night_urgency_window_hours", 3.5))
    night_boost_max = float(params.get("night_urgency_boost", 0.42))

    eligible: list[DecayScoredResort] = []
    closed: list[dict[str, object]] = []

    for cand in fine_candidates:
        if cand.ood_rejected:
            closed.append(
                {
                    "resort_id": cand.resort_id,
                    "reason": cand.ood_reason or "OOD_REJECTED",
                    "source": "pass_intent_ranker",
                }
            )
            continue
        resort = resorts_by_id.get(cand.resort_id)
        if resort is None:
            continue
        lift_dec = lift_decisions.get(cand.resort_id)
        if lift_dec is not None and not lift_dec.eligible:
            closed.append(
                {
                    "resort_id": cand.resort_id,
                    "reason": lift_dec.reason_code,
                    "primary_rule": lift_dec.primary_rule,
                    "matched_rules": list(lift_dec.matched_rules),
                    "source": "lift_capacity_fence",
                }
            )
            continue

        decay_factor, snow_quality = compute_snowpack_melt_decay(
            ambient_temp_c=resort.ambient_temp_c,
            hours_since_grooming=resort.hours_since_grooming,
            fresh_snow_24h_cm=resort.fresh_snow_24h_cm,
            snow_base_cm=resort.snow_base_cm,
            groomed_ratio=resort.groomed_ratio,
            melt_threshold_c=melt_thresh,
            melt_rate_per_deg_hour=melt_rate,
            fresh_snow_bonus_scale=fresh_scale,
            min_exp_exponent=min_exp,
            max_exp_exponent=max_exp,
        )
        urgency = compute_night_urgency_boost(
            resort=resort,
            night_preference=ctx.night_preference,
            window_hours=night_win,
            max_boost=night_boost_max,
            min_exp_exponent=min_exp,
            max_exp_exponent=max_exp,
        )
        cap_penalty = lift_dec.capacity_penalty if lift_dec is not None else 0.0
        open_lift_ratio = min(1.0, max(0.0, resort.open_lifts / max(1, resort.total_lifts)))
        # Normalize urgency to [0, 1] against the configured ceiling so the final reranker
        # can fuse it on the same scale as the quantile-calibrated channels.
        urgency_norm = (urgency / night_boost_max) if night_boost_max > 0.0 else 0.0
        urgency_norm = min(1.0, max(0.0, urgency_norm))
        combined = cand.calibrated_score + 0.65 * snow_quality + urgency - 0.50 * cap_penalty
        eligible.append(
            DecayScoredResort(
                resort_id=resort.resort_id,
                dominant_tier=resort.dominant_tier,
                region=resort.region,
                lift_eligible=True,
                lift_primary_rule=lift_dec.primary_rule if lift_dec else "OPEN",
                melt_decay_factor=decay_factor,
                night_urgency_boost=urgency,
                snowpack_quality_score=snow_quality,
                combined_utility=combined,
                ips_weight=cand.ips_weight,
                capacity_penalty=cap_penalty,
                open_lift_ratio=open_lift_ratio,
                queue_wait_min=int(resort.queue_wait_min),
                night_urgency_norm=urgency_norm,
            )
        )

    if not eligible:
        return "ALL_RESORTS_CLOSED_OR_OOD", [], closed
    eligible.sort(key=lambda r: (-r.combined_utility, r.resort_id))
    return "OK", eligible, closed
