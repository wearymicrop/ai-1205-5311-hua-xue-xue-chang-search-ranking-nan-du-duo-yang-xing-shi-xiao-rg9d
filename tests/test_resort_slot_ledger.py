"""Unit tests for resort_slot_ledger."""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from ski_resort_rank.core import QuotaVersionConflict, ResortStateDB
from ski_resort_rank.resort_slot_ledger import ResortSlotLedgerService


class TestResortSlotLedger(unittest.TestCase):
    def test_bootstrap_and_active_policy(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = ResortStateDB(Path(tmp) / "ski.db")
            svc = ResortSlotLedgerService(db)
            snap = svc.bootstrap(
                {"GREEN": 0.25, "BLUE": 0.35, "BLACK": 0.25, "PARK": 0.15},
                {"melt_threshold_c": 0.5},
            )
            self.assertEqual(snap.version, 1)
            self.assertEqual(len(snap.checksum), 64)
            self.assertEqual(svc.active_policy().version, 1)

    def test_largest_remainder_exact_conservation_for_all_k(self) -> None:
        """Hamilton largest-remainder quotas always sum strictly to top_k across k=1..15."""
        with tempfile.TemporaryDirectory() as tmp:
            db = ResortStateDB(Path(tmp) / "ski.db")
            svc = ResortSlotLedgerService(db)
            snap = svc.bootstrap(
                {"GREEN": 0.33, "BLUE": 0.33, "BLACK": 0.22, "PARK": 0.12},
                {},
            )
            for k in range(1, 16):
                plan = svc.compute_quotas(total_slots=k, snapshot=snap)
                self.assertTrue(plan.conservation_valid)
                self.assertEqual(sum(plan.quotas_by_tier.values()), k)

    def test_largest_remainder_tie_breaking_and_unnormalized_shares(self) -> None:
        """unnormalized shares (2.0, 2.0, 1.0) allocate (2, 2, 1) for k=5 without drift."""
        with tempfile.TemporaryDirectory() as tmp:
            db = ResortStateDB(Path(tmp) / "ski.db")
            svc = ResortSlotLedgerService(db)
            snap = svc.bootstrap({"GREEN": 2.0, "BLUE": 2.0, "BLACK": 1.0}, {})
            plan = svc.compute_quotas(total_slots=5, snapshot=snap)
            self.assertEqual(plan.quotas_by_tier, {"BLACK": 1, "BLUE": 2, "GREEN": 2})

    def test_optimistic_lock_rejects_stale_quota_publish(self) -> None:
        """stale expected_version throws QuotaVersionConflict on quota update."""
        with tempfile.TemporaryDirectory() as tmp:
            db = ResortStateDB(Path(tmp) / "ski.db")
            svc = ResortSlotLedgerService(db)
            svc.bootstrap({"GREEN": 0.25, "BLUE": 0.35, "BLACK": 0.25, "PARK": 0.15}, {})
            v2 = svc.publish_policy(1, "ops", {"GREEN": 0.30, "BLUE": 0.40, "BLACK": 0.20, "PARK": 0.10})
            self.assertEqual(v2.version, 2)
            with self.assertRaises(QuotaVersionConflict) as err:
                svc.publish_policy(1, "stale_ops", {"GREEN": 0.5, "BLUE": 0.5})
            self.assertEqual(err.exception.actual_ver, 2)

    def test_zero_total_slots_allocates_zero_with_conservation_true(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = ResortStateDB(Path(tmp) / "ski.db")
            svc = ResortSlotLedgerService(db)
            snap = svc.bootstrap({"GREEN": 0.5, "BLUE": 0.5}, {})
            plan = svc.compute_quotas(total_slots=0, snapshot=snap)
            self.assertTrue(plan.conservation_valid)
            self.assertEqual(sum(plan.quotas_by_tier.values()), 0)

    def test_checksum_changes_when_decay_params_or_shares_change(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = ResortStateDB(Path(tmp) / "ski.db")
            svc = ResortSlotLedgerService(db)
            v1 = svc.bootstrap({"GREEN": 0.5, "BLUE": 0.5}, {"melt_rate_per_deg_hour": 0.03})
            v2 = svc.publish_policy(1, "ops", {"GREEN": 0.5, "BLUE": 0.5}, {"melt_rate_per_deg_hour": 0.06})
            self.assertNotEqual(v1.checksum, v2.checksum)


if __name__ == "__main__":
    unittest.main()
