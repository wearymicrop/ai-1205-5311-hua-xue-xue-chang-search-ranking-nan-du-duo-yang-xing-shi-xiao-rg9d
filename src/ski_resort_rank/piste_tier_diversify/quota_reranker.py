"""Scale-invariant quantile score calibration and largest-remainder diversity reranking."""

from __future__ import annotations

from typing import Mapping, Sequence

from ..snowpack_decay_eval.contracts import DecayScoredResort
from .contracts import DiversifiedRankItem

# Contributions are fused on top of the scale-invariant quantile base. Both are
# bounded by fixed physical anchors (never batch extremes) so their magnitudes
# cannot drift with the candidate set and re-order similarly-scored resorts.
NIGHT_URGENCY_WEIGHT = 0.20
CONGESTION_WEIGHT = 0.24
CONGESTION_QUEUE_SOFT_MIN = 20.0
CONGESTION_QUEUE_HARD_MIN = 30.0
CONGESTION_QUEUE_IMPEDED_MIN = 30.0
CONGESTION_OPEN_RATIO_FLOOR = 0.25
CONTRIBUTION_TOLERANCE = 1e-9


def rank_quantile_map(scores: Mapping[str, float]) -> dict[str, float]:
    """Convert raw numeric scores into scale-invariant mid-rank quantiles in (0, 1]."""
    if not scores:
        return {}
    ordered = sorted(scores.items(), key=lambda item: (item[1], item[0]))
    n = len(ordered)
    if n == 1:
        return {ordered[0][0]: 1.0}
    out: dict[str, float] = {}
    i = 0
    while i < n:
        j = i + 1
        while j < n and abs(ordered[j][1] - ordered[i][1]) <= 1e-12:
            j += 1
        avg_pos = 0.5 * (i + j - 1)
        q = (avg_pos + 1.0) / n
        for k in range(i, j):
            out[ordered[k][0]] = q
        i = j
    return out


def _clamp01(value: float) -> float:
    return min(1.0, max(0.0, float(value)))


def compute_congestion_norm(
    resort: DecayScoredResort,
    queue_soft_min: float = CONGESTION_QUEUE_SOFT_MIN,
    queue_hard_min: float = CONGESTION_QUEUE_HARD_MIN,
    open_ratio_floor: float = CONGESTION_OPEN_RATIO_FLOOR,
) -> float:
    """Bounded congestion magnitude from fixed queue/open-ratio anchors (batch-invariant)."""
    hard = max(queue_soft_min + 1e-9, float(queue_hard_min))
    queue_sev = _clamp01((float(resort.queue_wait_min) - queue_soft_min) / (hard - queue_soft_min))
    if resort.open_lift_ratio < open_ratio_floor:
        open_sev = _clamp01((open_ratio_floor - resort.open_lift_ratio) / open_ratio_floor)
    else:
        open_sev = 0.0
    telemetry_sev = max(queue_sev, open_sev)
    return _clamp01(max(float(resort.capacity_penalty), telemetry_sev))


def is_congestion_impeded(
    resort: DecayScoredResort,
    queue_impeded_min: float = CONGESTION_QUEUE_IMPEDED_MIN,
    open_ratio_floor: float = CONGESTION_OPEN_RATIO_FLOOR,
) -> bool:
    """Resort is congested when fewer than 1/4 lifts run or queues exceed half an hour."""
    return resort.open_lift_ratio < open_ratio_floor or resort.queue_wait_min > queue_impeded_min


def _validate_contribution_decomposition(items: Sequence[DiversifiedRankItem]) -> bool:
    for item in items:
        if item.base_utility is None:
            continue
        expected = item.base_utility + item.night_urgency_contribution - item.congestion_contribution
        if abs(expected - item.rerank_score) > CONTRIBUTION_TOLERANCE * max(1.0, abs(item.rerank_score)):
            return False
    return True


def rerank_with_tier_quotas(
    eligible_resorts: Sequence[DecayScoredResort],
    intent_scores_by_id: Mapping[str, float],
    target_quotas: Mapping[str, int],
    top_k: int,
    max_consecutive_same_tier: int = 2,
    max_consecutive_same_region: int = 2,
    night_urgency_weight: float = NIGHT_URGENCY_WEIGHT,
    congestion_weight: float = CONGESTION_WEIGHT,
    queue_soft_min: float = CONGESTION_QUEUE_SOFT_MIN,
    queue_hard_min: float = CONGESTION_QUEUE_HARD_MIN,
    queue_impeded_min: float = CONGESTION_QUEUE_IMPEDED_MIN,
    open_ratio_floor: float = CONGESTION_OPEN_RATIO_FLOOR,
) -> tuple[str, list[DiversifiedRankItem], dict[str, int], bool]:
    """Select top_k resorts balancing quantile utility, night urgency, lift congestion, quotas."""
    if not eligible_resorts or top_k <= 0:
        return "NO_ELIGIBLE_RESORTS", [], {}, True

    snow_raw = {r.resort_id: r.snowpack_quality_score for r in eligible_resorts}
    intent_raw = {
        r.resort_id: intent_scores_by_id.get(r.resort_id, r.combined_utility)
        for r in eligible_resorts
    }
    q_snow = rank_quantile_map(snow_raw)
    q_intent = rank_quantile_map(intent_raw)

    # Blend quantile-calibrated channels + bounded IPS exposure bonus (scale-invariant)
    base_scores: dict[str, float] = {}
    night_contribs: dict[str, float] = {}
    congestion_contribs: dict[str, float] = {}
    congestion_norms: dict[str, float] = {}
    impeded_by_id: dict[str, bool] = {}
    final_scores: dict[str, float] = {}
    for r in eligible_resorts:
        ips_bonus = min(0.18, 0.04 * (r.ips_weight - 1.0))
        base = 0.55 * q_intent[r.resort_id] + 0.45 * q_snow[r.resort_id] + ips_bonus
        night_contrib = float(night_urgency_weight) * _clamp01(r.night_urgency_norm)
        congestion_norm = compute_congestion_norm(
            r, queue_soft_min=queue_soft_min, queue_hard_min=queue_hard_min, open_ratio_floor=open_ratio_floor
        )
        congestion_contrib = float(congestion_weight) * congestion_norm
        impeded = is_congestion_impeded(
            r, queue_impeded_min=queue_impeded_min, open_ratio_floor=open_ratio_floor
        )
        base_scores[r.resort_id] = base
        night_contribs[r.resort_id] = night_contrib
        congestion_norms[r.resort_id] = congestion_norm
        congestion_contribs[r.resort_id] = congestion_contrib
        impeded_by_id[r.resort_id] = impeded
        final_scores[r.resort_id] = base + night_contrib - congestion_contrib

    remaining = list(eligible_resorts)
    remaining.sort(key=lambda r: (-final_scores[r.resort_id], r.resort_id))

    effective_k = min(top_k, len(remaining))
    tier_counts: dict[str, int] = {t: 0 for t in target_quotas}
    selected: list[tuple[DecayScoredResort, float, bool]] = []

    def _violates_window(cand: DecayScoredResort) -> bool:
        if len(selected) >= max_consecutive_same_tier:
            tail_tiers = [s[0].dominant_tier for s in selected[-max_consecutive_same_tier:]]
            if all(t == cand.dominant_tier for t in tail_tiers):
                return True
        if len(selected) >= max_consecutive_same_region:
            tail_regions = [s[0].region for s in selected[-max_consecutive_same_region:]]
            if all(reg == cand.region for reg in tail_regions):
                return True
        return False

    def _blocked_by_dominance(cand: DecayScoredResort, pool: Sequence[DecayScoredResort]) -> bool:
        """At equal snowpack quality, an impeded resort may not precede a flowing one."""
        if not impeded_by_id.get(cand.resort_id, False):
            return False
        cand_q = q_snow[cand.resort_id]
        for other in pool:
            if other.resort_id == cand.resort_id or impeded_by_id.get(other.resort_id, False):
                continue
            if abs(q_snow[other.resort_id] - cand_q) <= 1e-12:
                return True
        return False

    while remaining and len(selected) < effective_k:
        blocked_ids = {r.resort_id for r in remaining if _blocked_by_dominance(r, remaining)}
        if len(blocked_ids) >= len(remaining):
            blocked_ids = set()

        best_idx = 0
        best_priority = (-999.0, -999.0, "")
        for idx, cand in enumerate(remaining):
            tier = cand.dominant_tier
            quota_needed = tier_counts.get(tier, 0) < target_quotas.get(tier, 0)
            window_ok = not _violates_window(cand)
            tier_bonus = 2.0 if quota_needed else 0.0
            window_bonus = 1.0 if window_ok else 0.0
            blocked_penalty = -10.0 if cand.resort_id in blocked_ids else 0.0
            adj_score = final_scores[cand.resort_id] + tier_bonus + window_bonus + blocked_penalty
            key = (adj_score, final_scores[cand.resort_id], cand.resort_id)
            if (key[0] > best_priority[0]) or (
                abs(key[0] - best_priority[0]) <= 1e-12 and (key[1] > best_priority[1] or (abs(key[1] - best_priority[1]) <= 1e-12 and key[2] < best_priority[2]))
            ):
                best_priority = key
                best_idx = idx

        chosen = remaining.pop(best_idx)
        c_tier = chosen.dominant_tier
        was_quota_needed = tier_counts.get(c_tier, 0) < target_quotas.get(c_tier, 0)
        tier_counts[c_tier] = tier_counts.get(c_tier, 0) + 1
        selected.append((chosen, final_scores[chosen.resort_id], was_quota_needed))

    items = [
        DiversifiedRankItem(
            final_rank=idx + 1,
            resort_id=cand.resort_id,
            dominant_tier=cand.dominant_tier,
            region=cand.region,
            rerank_score=score,
            quantile_intent=q_intent[cand.resort_id],
            quantile_snowpack=q_snow[cand.resort_id],
            quota_satisfied=q_flag,
            base_utility=base_scores[cand.resort_id],
            night_urgency_contribution=night_contribs[cand.resort_id],
            congestion_contribution=congestion_contribs[cand.resort_id],
            congestion_norm=congestion_norms[cand.resort_id],
            congestion_impeded=impeded_by_id[cand.resort_id],
        )
        for idx, (cand, score, q_flag) in enumerate(selected)
    ]
    reconciliation_ok = _validate_contribution_decomposition(items)
    return "OK", items, tier_counts, reconciliation_ok
