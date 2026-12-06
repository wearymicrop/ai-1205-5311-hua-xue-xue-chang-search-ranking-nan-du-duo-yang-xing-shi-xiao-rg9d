"""Unit tests for lift_capacity_fence."""

from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

from ski_resort_rank.core import QuotaVersionConflict, ResortStateDB
from ski_resort_rank.lift_capacity_fence import LiftCapacityFenceService

SEED_PATH = Path(__file__).resolve().parents[1] / "sample_data/resort_inventory_seed.json"


class TestLiftCapacityFence(unittest.TestCase):
    def _load_seed(self) -> dict:
        return json.loads(SEED_PATH.read_text(encoding="utf-8"))

    def test_bootstrap_creates_v1_lift_snapshot_in_wal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = ResortStateDB(Path(tmp) / "ski.db")
            svc = LiftCapacityFenceService(db)
            seed = self._load_seed()
            snap = svc.bootstrap(seed["resorts"], seed["lift_rules"])
            self.assertEqual(snap.version, 1)
            self.assertEqual(db.wal_status().lower(), "wal")
            self.assertEqual(len(snap.resorts), 10)

    def test_optimistic_lock_rejects_stale_lift_update(self) -> None:
        """stale expected_version raises QuotaVersionConflict instead of overwriting."""
        with tempfile.TemporaryDirectory() as tmp:
            db = ResortStateDB(Path(tmp) / "ski.db")
            svc = LiftCapacityFenceService(db)
            seed = self._load_seed()
            svc.bootstrap(seed["resorts"], seed["lift_rules"])
            v2 = svc.publish_update(expected_version=1, author="patrol", lift_rules=[])
            self.assertEqual(v2.version, 2)
            with self.assertRaises(QuotaVersionConflict) as err:
                svc.publish_update(expected_version=1, author="stale_patrol", lift_rules=[])
            self.assertEqual(err.exception.actual_ver, 2)

    def test_avalanche_wind_queue_precedence_order_invariant(self) -> None:
        """simultaneous rules resolve strictly by severity rank regardless of rule ordering."""
        with tempfile.TemporaryDirectory() as tmp:
            db = ResortStateDB(Path(tmp) / "ski.db")
            svc = LiftCapacityFenceService(db)
            seed = self._load_seed()
            svc.bootstrap(seed["resorts"], [])
            r_queue = {"rule_id": "R1", "resort_id": "RES-CHONGLI-WANLONG", "rule_type": "QUEUE_SATURATED", "status": "LIMITED", "reason_code": "Q_LONG"}
            r_wind = {"rule_id": "R2", "resort_id": "RES-CHONGLI-WANLONG", "rule_type": "WIND_HOLD", "status": "CLOSED", "reason_code": "GUST_24MS"}
            r_aval = {"rule_id": "R3", "resort_id": "RES-CHONGLI-WANLONG", "rule_type": "AVALANCHE_CLOSURE", "status": "CLOSED", "reason_code": "RIDGE_BLAST"}

            s_a = svc.publish_update(1, "ops", [r_queue, r_wind, r_aval])
            s_b = svc.publish_update(2, "ops", [r_aval, r_queue, r_wind])

            dec_a = svc.evaluate_all(s_a.resorts, s_a)["RES-CHONGLI-WANLONG"]
            dec_b = svc.evaluate_all(s_b.resorts, s_b)["RES-CHONGLI-WANLONG"]
            self.assertEqual(dec_a.primary_rule, "AVALANCHE_CLOSURE")
            self.assertEqual(dec_b.primary_rule, "AVALANCHE_CLOSURE")
            self.assertFalse(dec_a.eligible)
            self.assertEqual(dec_a.matched_rules, dec_b.matched_rules)

    def test_night_preference_blocks_resorts_without_night_session(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = ResortStateDB(Path(tmp) / "ski.db")
            svc = LiftCapacityFenceService(db)
            seed = self._load_seed()
            snap = svc.bootstrap(seed["resorts"], seed["lift_rules"])
            decs = svc.evaluate_all(snap.resorts, snap, night_preference=True)
            self.assertFalse(decs["RES-CHONGLI-WANLONG"].eligible)
            self.assertEqual(decs["RES-CHONGLI-WANLONG"].primary_rule, "NIGHT_CUTOFF")
            self.assertTrue(decs["RES-CHONGLI-FULONG"].eligible)

    def test_zero_lifts_open_blocks_resort(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = ResortStateDB(Path(tmp) / "ski.db")
            svc = LiftCapacityFenceService(db)
            seed = self._load_seed()
            raw = dict(seed["resorts"][0])
            raw["open_lifts"] = 0
            snap = svc.bootstrap([raw], [])
            dec = svc.evaluate_all(snap.resorts, snap)[raw["resort_id"]]
            self.assertFalse(dec.eligible)
            self.assertEqual(dec.primary_rule, "ZERO_LIFTS_OPEN")

    def test_queue_wait_penalty_keeps_resort_eligible_when_no_closure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = ResortStateDB(Path(tmp) / "ski.db")
            svc = LiftCapacityFenceService(db, {"max_queue_wait_min": 20})
            seed = self._load_seed()
            snap = svc.bootstrap(seed["resorts"], [])
            dec = svc.evaluate_all(snap.resorts, snap)["RES-HEBEI-YUNFENG"]
            self.assertTrue(dec.eligible)
            self.assertEqual(dec.primary_rule, "QUEUE_SATURATED")
            self.assertGreater(dec.capacity_penalty, 0.0)


if __name__ == "__main__":
    unittest.main()
