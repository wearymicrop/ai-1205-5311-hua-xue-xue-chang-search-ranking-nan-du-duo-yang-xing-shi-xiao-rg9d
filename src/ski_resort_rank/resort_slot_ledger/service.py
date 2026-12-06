"""Public service facade for resort_slot_ledger."""

from __future__ import annotations

from typing import Mapping

from ..core import ResortStateDB
from .contracts import QuotaAllocationPlan, QuotaPolicySnapshot
from .quota_store import QuotaVersionStore, allocate_largest_remainder_quotas


class ResortSlotLedgerService:
    """Manages versioned piste difficulty shares and exact integer slot allocations."""

    def __init__(self, db: ResortStateDB) -> None:
        self._store = QuotaVersionStore(db)

    def bootstrap(
        self,
        tier_shares: Mapping[str, float],
        decay_params: Mapping[str, float],
        initial_version: int = 1,
    ) -> QuotaPolicySnapshot:
        return self._store.bootstrap(tier_shares, decay_params, initial_version=initial_version)

    def active_policy(self) -> QuotaPolicySnapshot:
        return self._store.current_policy()

    def publish_policy(
        self,
        expected_version: int,
        author: str,
        tier_shares: Mapping[str, float],
        decay_params: Mapping[str, float] | None = None,
    ) -> QuotaPolicySnapshot:
        return self._store.update_policy(
            expected_version=expected_version,
            author=author,
            tier_shares=tier_shares,
            decay_params=decay_params,
        )

    def compute_quotas(
        self,
        total_slots: int,
        snapshot: QuotaPolicySnapshot | None = None,
    ) -> QuotaAllocationPlan:
        policy = snapshot or self.active_policy()
        quotas, remainders = allocate_largest_remainder_quotas(policy.tier_shares, total_slots)
        expected_sum = max(0, total_slots) if policy.tier_shares else 0
        return QuotaAllocationPlan(
            total_slots=total_slots,
            policy_version=policy.version,
            quotas_by_tier=quotas,
            remainders=remainders,
            conservation_valid=(sum(quotas.values()) == expected_sum),
        )
