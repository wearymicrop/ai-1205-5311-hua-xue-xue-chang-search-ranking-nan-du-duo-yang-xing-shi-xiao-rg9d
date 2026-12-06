"""Hamilton largest-remainder tier quota allocator and WAL quota store."""

from __future__ import annotations

import json
import math
from typing import Any, Mapping

from ..core import QuotaVersionConflict, ResortStateDB, hash_canonical_json, utc_now_iso
from .contracts import QuotaAllocationPlan, QuotaPolicySnapshot


def allocate_largest_remainder_quotas(
    tier_shares: Mapping[str, float],
    total_slots: int,
) -> tuple[dict[str, int], dict[str, float]]:
    """Allocate integer slots via Hamilton largest-remainder method with strict sum conservation."""
    if total_slots <= 0 or not tier_shares:
        return {str(k): 0 for k in tier_shares}, {str(k): 0.0 for k in tier_shares}

    cleaned = {str(k).upper(): max(0.0, float(v)) for k, v in tier_shares.items()}
    total_weight = sum(cleaned.values())
    if total_weight <= 0.0:
        tiers = sorted(cleaned)
        base = total_slots // len(tiers)
        rem = total_slots % len(tiers)
        quotas = {t: base + (1 if idx < rem else 0) for idx, t in enumerate(tiers)}
        return quotas, {t: 0.0 for t in tiers}

    exact_quotas = {tier: (weight / total_weight) * total_slots for tier, weight in cleaned.items()}
    floors = {tier: int(math.floor(val)) for tier, val in exact_quotas.items()}
    remainders = {tier: exact_quotas[tier] - floors[tier] for tier in exact_quotas}

    deficit = total_slots - sum(floors.values())
    # Deterministic tie-breaker: largest remainder desc, then share desc, then tier name asc
    ranked_tiers = sorted(
        remainders.keys(),
        key=lambda t: (-remainders[t], -cleaned[t], t),
    )
    quotas = dict(floors)
    for idx in range(deficit):
        tier = ranked_tiers[idx % len(ranked_tiers)]
        quotas[tier] += 1
    return quotas, remainders


class QuotaVersionStore:
    """SQLite WAL repository for piste difficulty quota policies."""

    POINTER_KEY = "quota_policy"

    def __init__(self, db: ResortStateDB) -> None:
        self.db = db

    def bootstrap(
        self,
        tier_shares: Mapping[str, float],
        decay_params: Mapping[str, float],
        initial_version: int = 1,
    ) -> QuotaPolicySnapshot:
        with self.db.run_locked_transaction() as conn:
            ptr = conn.execute(
                "SELECT active_version FROM policy_pointers WHERE pointer_name = ?;",
                (self.POINTER_KEY,),
            ).fetchone()
            if ptr is not None:
                return self._fetch_version(conn, int(ptr["active_version"]))

            norm_shares = {str(k).upper(): float(v) for k, v in sorted(tier_shares.items())}
            norm_decay = {str(k): float(v) for k, v in sorted(decay_params.items())}
            checksum = hash_canonical_json({"tier_shares": norm_shares, "decay_params": norm_decay})
            now = utc_now_iso()
            conn.execute(
                """
                INSERT INTO quota_policy_versions(version, checksum, shares_json, decay_params_json, author, created_at_utc)
                VALUES (?, ?, ?, ?, ?, ?);
                """,
                (
                    initial_version,
                    checksum,
                    json.dumps(norm_shares, sort_keys=True),
                    json.dumps(norm_decay, sort_keys=True),
                    "seed_bootstrap",
                    now,
                ),
            )
            conn.execute(
                """
                INSERT INTO policy_pointers(pointer_name, active_version, checksum, updated_at_utc)
                VALUES (?, ?, ?, ?);
                """,
                (self.POINTER_KEY, initial_version, checksum, now),
            )
            return QuotaPolicySnapshot(
                version=initial_version,
                checksum=checksum,
                tier_shares=norm_shares,
                decay_params=norm_decay,
                author="seed_bootstrap",
                created_at_utc=now,
            )

    def _fetch_version(self, conn: Any, version: int) -> QuotaPolicySnapshot:
        row = conn.execute(
            """
            SELECT version, checksum, shares_json, decay_params_json, author, created_at_utc
            FROM quota_policy_versions
            WHERE version = ?;
            """,
            (version,),
        ).fetchone()
        if row is None:
            raise KeyError(f"Quota version {version} not found")
        return QuotaPolicySnapshot(
            version=int(row["version"]),
            checksum=str(row["checksum"]),
            tier_shares={str(k): float(v) for k, v in json.loads(row["shares_json"]).items()},
            decay_params={str(k): float(v) for k, v in json.loads(row["decay_params_json"]).items()},
            author=str(row["author"]),
            created_at_utc=str(row["created_at_utc"]),
        )

    def current_policy(self) -> QuotaPolicySnapshot:
        with self.db.read_session() as conn:
            ptr = conn.execute(
                "SELECT active_version FROM policy_pointers WHERE pointer_name = ?;",
                (self.POINTER_KEY,),
            ).fetchone()
            if ptr is None:
                raise RuntimeError("Quota policy ledger not bootstrapped")
            return self._fetch_version(conn, int(ptr["active_version"]))

    def update_policy(
        self,
        expected_version: int,
        author: str,
        tier_shares: Mapping[str, float],
        decay_params: Mapping[str, float] | None = None,
    ) -> QuotaPolicySnapshot:
        with self.db.run_locked_transaction() as conn:
            ptr = conn.execute(
                "SELECT active_version FROM policy_pointers WHERE pointer_name = ?;",
                (self.POINTER_KEY,),
            ).fetchone()
            if ptr is None:
                raise RuntimeError("Quota policy ledger not bootstrapped")
            current_ver = int(ptr["active_version"])
            if expected_version != current_ver:
                raise QuotaVersionConflict("quota_policy", expected_version, current_ver)

            prev = self._fetch_version(conn, current_ver)
            norm_shares = {str(k).upper(): float(v) for k, v in sorted(tier_shares.items())}
            norm_decay = (
                {str(k): float(v) for k, v in sorted(decay_params.items())}
                if decay_params is not None
                else dict(prev.decay_params)
            )
            next_ver = current_ver + 1
            checksum = hash_canonical_json({"tier_shares": norm_shares, "decay_params": norm_decay})
            now = utc_now_iso()
            conn.execute(
                """
                INSERT INTO quota_policy_versions(version, checksum, shares_json, decay_params_json, author, created_at_utc)
                VALUES (?, ?, ?, ?, ?, ?);
                """,
                (
                    next_ver,
                    checksum,
                    json.dumps(norm_shares, sort_keys=True),
                    json.dumps(norm_decay, sort_keys=True),
                    author,
                    now,
                ),
            )
            conn.execute(
                """
                UPDATE policy_pointers
                SET active_version = ?, checksum = ?, updated_at_utc = ?
                WHERE pointer_name = ?;
                """,
                (next_ver, checksum, now, self.POINTER_KEY),
            )
            return QuotaPolicySnapshot(
                version=next_ver,
                checksum=checksum,
                tier_shares=norm_shares,
                decay_params=norm_decay,
                author=author,
                created_at_utc=now,
            )
