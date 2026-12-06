"""Batch-invariant slope feature engineering and OOD elevation/season rejection."""

from __future__ import annotations

import math
from typing import Any, Sequence

from ..lift_capacity_fence.contracts import ResortTelemetry
from .contracts import ResortFeatureFrame, SkiQueryContext


def check_ood_boundaries(
    resort: ResortTelemetry,
    ctx: SkiQueryContext,
    cfg: dict[str, Any],
) -> tuple[bool, str]:
    """Detect out-of-distribution elevation, season, and non-finite sensor telemetry."""
    valid_months = set(int(m) for m in cfg.get("valid_season_months", (10, 11, 12, 1, 2, 3, 4, 5)))
    if int(ctx.season_month) not in valid_months:
        return True, f"OOD_OFF_SEASON_MONTH_{ctx.season_month}"

    numeric_fields = (
        resort.base_elevation_m,
        resort.summit_elevation_m,
        resort.fresh_snow_24h_cm,
        resort.snow_base_cm,
        resort.ambient_temp_c,
        resort.hours_since_grooming,
        resort.groomed_ratio,
    )
    if any(not math.isfinite(val) for val in numeric_fields):
        return True, "OOD_NON_FINITE_TELEMETRY"

    min_elev = float(cfg.get("min_base_elevation_m", 150.0))
    max_elev = float(cfg.get("max_summit_elevation_m", 5600.0))
    if resort.base_elevation_m < min_elev or resort.summit_elevation_m > max_elev:
        return True, "OOD_ELEVATION_OUT_OF_RANGE"
    if resort.summit_elevation_m <= resort.base_elevation_m:
        return True, "OOD_INVERTED_SLOPE_ELEVATION"

    min_temp = float(cfg.get("min_ambient_temp_c", -45.0))
    max_temp = float(cfg.get("max_ambient_temp_c", 22.0))
    if resort.ambient_temp_c < min_temp or resort.ambient_temp_c > max_temp:
        return True, "OOD_EXTREME_AMBIENT_TEMP"

    snowmaking_gate_c = float(cfg.get("ood_requires_snowmaking_above_c", 6.0))
    if resort.ambient_temp_c > snowmaking_gate_c and not resort.snowmaking_active and resort.snow_base_cm < 15.0:
        return True, "OOD_NO_SNOWPACK_HIGH_TEMP"

    return False, ""


def extract_single_resort_frame(
    resort: ResortTelemetry,
    ctx: SkiQueryContext,
    cfg: dict[str, Any],
    valid_mask: bool = True,
) -> ResortFeatureFrame:
    """Compute strictly batch-invariant normalized features using fixed physical anchors."""
    if not valid_mask:
        return ResortFeatureFrame(
            resort_id=resort.resort_id,
            valid_mask=False,
            ood_rejected=False,
            ood_reason="MASKED_PAD_SLOT",
            vertical_drop_norm=0.0,
            fresh_snow_norm=0.0,
            snow_depth_norm=0.0,
            groomed_ratio=0.0,
            pass_match_flag=0.0,
            tier_match_flag=0.0,
            lift_open_ratio=0.0,
            night_ready_flag=0.0,
        )

    is_ood, ood_reason = check_ood_boundaries(resort, ctx, cfg)
    if is_ood:
        return ResortFeatureFrame(
            resort_id=resort.resort_id,
            valid_mask=True,
            ood_rejected=True,
            ood_reason=ood_reason,
            vertical_drop_norm=0.0,
            fresh_snow_norm=0.0,
            snow_depth_norm=0.0,
            groomed_ratio=0.0,
            pass_match_flag=0.0,
            tier_match_flag=0.0,
            lift_open_ratio=0.0,
            night_ready_flag=0.0,
        )

    vertical_drop = max(0.0, resort.summit_elevation_m - resort.base_elevation_m)
    vertical_drop_norm = min(1.0, vertical_drop / 1500.0)
    fresh_snow_norm = min(1.0, max(0.0, resort.fresh_snow_24h_cm) / 40.0)
    snow_depth_norm = min(1.0, max(0.0, resort.snow_base_cm) / 200.0)
    groomed = min(1.0, max(0.0, resort.groomed_ratio))
    pass_match = 1.0 if ctx.pass_intent.upper() in resort.accepted_passes else 0.0
    tier_match = 1.0 if ctx.skill_tier.upper() in resort.supported_tiers else 0.0
    lift_ratio = min(1.0, max(0.0, resort.open_lifts / max(1, resort.total_lifts)))
    night_ready = 1.0 if (resort.night_session_open and resort.hours_to_night_close > 0.05) else 0.0

    return ResortFeatureFrame(
        resort_id=resort.resort_id,
        valid_mask=True,
        ood_rejected=False,
        ood_reason="",
        vertical_drop_norm=vertical_drop_norm,
        fresh_snow_norm=fresh_snow_norm,
        snow_depth_norm=snow_depth_norm,
        groomed_ratio=groomed,
        pass_match_flag=pass_match,
        tier_match_flag=tier_match,
        lift_open_ratio=lift_ratio,
        night_ready_flag=night_ready,
    )


def assemble_feature_batch(
    resorts: Sequence[ResortTelemetry],
    ctx: SkiQueryContext,
    cfg: dict[str, Any],
    masks: Sequence[bool] | None = None,
) -> tuple[str, list[ResortFeatureFrame], list[dict[str, str]]]:
    """Assemble features for a batch with optional padding masks while maintaining batch invariance."""
    if not resorts:
        return "EMPTY_RESORT_INPUT", [], []

    frames: list[ResortFeatureFrame] = []
    ood_rejections: list[dict[str, str]] = []
    for idx, resort in enumerate(resorts):
        is_valid = True if masks is None or idx >= len(masks) else bool(masks[idx])
        frame = extract_single_resort_frame(resort, ctx, cfg, valid_mask=is_valid)
        frames.append(frame)
        if frame.valid_mask and frame.ood_rejected:
            ood_rejections.append({"resort_id": frame.resort_id, "reason": frame.ood_reason})

    active_valid = [f for f in frames if f.valid_mask and not f.ood_rejected]
    if not active_valid:
        return "ALL_OOD_REJECTED" if ood_rejections else "EMPTY_RESORT_INPUT", frames, ood_rejections
    return "OK", frames, ood_rejections
