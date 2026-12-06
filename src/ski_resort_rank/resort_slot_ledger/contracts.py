"""Data contracts for piste difficulty quota policy and Hamilton slot allocation."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class QuotaPolicySnapshot:
    """Versioned difficulty-tier quota shares and decay policy parameters."""

    version: int
    checksum: str
    tier_shares: dict[str, float]
    decay_params: dict[str, float]
    author: str
    created_at_utc: str

    def to_dict(self) -> dict[str, object]:
        return {
            "version": self.version,
            "checksum": self.checksum,
            "tier_shares": dict(self.tier_shares),
            "decay_params": dict(self.decay_params),
            "author": self.author,
            "created_at_utc": self.created_at_utc,
        }


@dataclass(frozen=True)
class QuotaAllocationPlan:
    """Exact integer slot allocation per piste difficulty tier summing to total_slots."""

    total_slots: int
    policy_version: int
    quotas_by_tier: dict[str, int]
    remainders: dict[str, float]
    conservation_valid: bool

    def to_dict(self) -> dict[str, object]:
        return {
            "total_slots": self.total_slots,
            "policy_version": self.policy_version,
            "quotas_by_tier": dict(self.quotas_by_tier),
            "remainders": {k: round(v, 6) for k, v in self.remainders.items()},
            "conservation_valid": self.conservation_valid,
        }
