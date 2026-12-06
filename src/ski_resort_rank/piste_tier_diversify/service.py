"""Public service facade for piste_tier_diversify."""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from ..resort_slot_ledger.contracts import QuotaPolicySnapshot
from ..resort_slot_ledger.service import ResortSlotLedgerService
from ..snowpack_decay_eval.contracts import DecayScoredResort
from .contracts import DiversifiedSlate
from .quota_reranker import rank_quantile_map, rerank_with_tier_quotas


class PisteTierDiversifyService:
    """Applies Hamilton difficulty-tier quotas and sliding-window diversity reranking."""

    def __init__(self, policy_cfg: dict[str, Any] | None = None) -> None:
        cfg = policy_cfg or {}
        self.default_top_k = int(cfg.get("default_top_k", 6))
        self.max_consecutive_same_tier = int(cfg.get("max_consecutive_same_tier", 2))
        self.max_consecutive_same_region = int(cfg.get("max_consecutive_same_region", 2))
        self.night_urgency_weight = float(cfg.get("night_urgency_weight", 0.20))
        self.congestion_weight = float(cfg.get("congestion_weight", 0.24))
        self.queue_soft_min = float(cfg.get("congestion_queue_soft_min", 20.0))
        self.queue_hard_min = float(cfg.get("congestion_queue_hard_min", 30.0))
        self.queue_impeded_min = float(cfg.get("congestion_impeded_queue_min", 30.0))
        self.open_ratio_floor = float(cfg.get("congestion_open_ratio_floor", 0.25))

    def diversify(
        self,
        eligible_resorts: Sequence[DecayScoredResort],
        intent_scores_by_id: Mapping[str, float],
        quota_policy: QuotaPolicySnapshot,
        slot_ledger: ResortSlotLedgerService,
        top_k: int | None = None,
    ) -> DiversifiedSlate:
        k = max(1, int(top_k or self.default_top_k))
        effective_slots = min(k, len(eligible_resorts))
        plan = slot_ledger.compute_quotas(total_slots=effective_slots, snapshot=quota_policy)
        status_code, items, actual_counts, reconciliation_ok = rerank_with_tier_quotas(
            eligible_resorts=eligible_resorts,
            intent_scores_by_id=intent_scores_by_id,
            target_quotas=plan.quotas_by_tier,
            top_k=k,
            max_consecutive_same_tier=self.max_consecutive_same_tier,
            max_consecutive_same_region=self.max_consecutive_same_region,
            night_urgency_weight=self.night_urgency_weight,
            congestion_weight=self.congestion_weight,
            queue_soft_min=self.queue_soft_min,
            queue_hard_min=self.queue_hard_min,
            queue_impeded_min=self.queue_impeded_min,
            open_ratio_floor=self.open_ratio_floor,
        )
        conservation_ok = plan.conservation_valid and (sum(actual_counts.values()) == len(items))
        return DiversifiedSlate(
            status_code=status_code,
            quota_version=quota_policy.version,
            requested_top_k=k,
            target_quotas=plan.quotas_by_tier,
            actual_tier_counts=actual_counts,
            quota_conservation_ok=conservation_ok,
            items=tuple(items),
            contribution_reconciliation_ok=reconciliation_ok,
            contribution_mismatch_ids=() if reconciliation_ok else tuple(i.resort_id for i in items),
        )

    @staticmethod
    def quantile_calibrate(scores: Mapping[str, float]) -> dict[str, float]:
        return rank_quantile_map(scores)
