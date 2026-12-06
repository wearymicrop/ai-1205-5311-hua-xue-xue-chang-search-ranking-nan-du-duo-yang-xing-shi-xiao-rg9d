"""Scale-invariant quantile score calibration and largest-remainder diversity reranking."""

from __future__ import annotations

from typing import Mapping, Sequence

from ..snowpack_decay_eval.contracts import DecayScoredResort
from .contracts import DiversifiedRankItem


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


def rerank_with_tier_quotas(
    eligible_resorts: Sequence[DecayScoredResort],
    intent_scores_by_id: Mapping[str, float],
    target_quotas: Mapping[str, int],
    top_k: int,
    max_consecutive_same_tier: int = 2,
    max_consecutive_same_region: int = 2,
) -> tuple[str, list[DiversifiedRankItem], dict[str, int]]:
    """Select top_k resorts balancing quantile-calibrated utility, tier quotas, and sliding diversity."""
    if not eligible_resorts or top_k <= 0:
        return "NO_ELIGIBLE_RESORTS", [], {}

    snow_raw = {r.resort_id: r.snowpack_quality_score for r in eligible_resorts}
    intent_raw = {
        r.resort_id: intent_scores_by_id.get(r.resort_id, r.combined_utility)
        for r in eligible_resorts
    }
    q_snow = rank_quantile_map(snow_raw)
    q_intent = rank_quantile_map(intent_raw)

    # Blend quantile-calibrated channels + bounded IPS exposure bonus (scale-invariant)
    base_scores: dict[str, float] = {}
    for r in eligible_resorts:
        ips_bonus = min(0.18, 0.04 * (r.ips_weight - 1.0))
        base_scores[r.resort_id] = 0.55 * q_intent[r.resort_id] + 0.45 * q_snow[r.resort_id] + ips_bonus

    remaining = list(eligible_resorts)
    remaining.sort(key=lambda r: (-base_scores[r.resort_id], r.resort_id))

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

    while remaining and len(selected) < effective_k:
        best_idx = 0
        best_priority = (-999.0, -999.0, "")
        for idx, cand in enumerate(remaining):
            tier = cand.dominant_tier
            quota_needed = tier_counts.get(tier, 0) < target_quotas.get(tier, 0)
            window_ok = not _violates_window(cand)
            # Prioritize candidates that both satisfy needed difficulty quota and diversity window
            tier_bonus = 2.0 if quota_needed else 0.0
            window_bonus = 1.0 if window_ok else 0.0
            adj_score = base_scores[cand.resort_id] + tier_bonus + window_bonus
            key = (adj_score, base_scores[cand.resort_id], cand.resort_id)
            if (key[0] > best_priority[0]) or (
                abs(key[0] - best_priority[0]) <= 1e-12 and (key[1] > best_priority[1] or (abs(key[1] - best_priority[1]) <= 1e-12 and key[2] < best_priority[2]))
            ):
                best_priority = key
                best_idx = idx

        chosen = remaining.pop(best_idx)
        c_tier = chosen.dominant_tier
        was_quota_needed = tier_counts.get(c_tier, 0) < target_quotas.get(c_tier, 0)
        tier_counts[c_tier] = tier_counts.get(c_tier, 0) + 1
        selected.append((chosen, base_scores[chosen.resort_id], was_quota_needed))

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
        )
        for idx, (cand, score, q_flag) in enumerate(selected)
    ]
    return "OK", items, tier_counts
