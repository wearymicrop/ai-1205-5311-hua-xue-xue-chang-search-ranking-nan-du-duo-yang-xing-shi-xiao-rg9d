"""Unit tests for piste_tier_diversify."""

from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

from ski_resort_rank.core import ResortStateDB
from ski_resort_rank.piste_tier_diversify import PisteTierDiversifyService
from ski_resort_rank.resort_slot_ledger import ResortSlotLedgerService
from ski_resort_rank.snowpack_decay_eval.contracts import DecayScoredResort

CFG_PATH = Path(__file__).resolve().parents[1] / "configs/ski_rank_policy.json"


def _decay_item(
    rid: str,
    tier: str,
    region: str,
    snow_q: float,
    ips_w: float = 1.0,
    capacity_penalty: float = 0.0,
    open_lift_ratio: float = 1.0,
    queue_wait_min: int = 0,
    night_urgency_norm: float = 0.0,
) -> DecayScoredResort:
    return DecayScoredResort(
        resort_id=rid,
        dominant_tier=tier,
        region=region,
        lift_eligible=True,
        lift_primary_rule="OPEN",
        melt_decay_factor=1.0,
        night_urgency_boost=night_urgency_norm,
        snowpack_quality_score=snow_q,
        combined_utility=snow_q,
        ips_weight=ips_w,
        capacity_penalty=capacity_penalty,
        open_lift_ratio=open_lift_ratio,
        queue_wait_min=queue_wait_min,
        night_urgency_norm=night_urgency_norm,
    )


class TestPisteTierDiversify(unittest.TestCase):
    def _make_ledger(self, tmp_dir: str):
        cfg = json.loads(CFG_PATH.read_text(encoding="utf-8"))
        db = ResortStateDB(Path(tmp_dir) / "ski.db")
        ledger = ResortSlotLedgerService(db)
        snap = ledger.bootstrap(cfg["piste_diversify"]["tier_shares"], cfg["snowpack_decay"])
        div = PisteTierDiversifyService(cfg["piste_diversify"])
        return ledger, div, snap

    def test_largest_remainder_tier_quota_conservation(self) -> None:
        """final slate satisfies sum(actual_tier_counts) == top_k and matches target quotas."""
        with tempfile.TemporaryDirectory() as tmp:
            ledger, div, snap = self._make_ledger(tmp)
            pool = [
                _decay_item("R-G1", "GREEN", "JILIN", 0.90),
                _decay_item("R-G2", "GREEN", "CHONGLI", 0.80),
                _decay_item("R-B1", "BLUE", "CHONGLI", 0.92),
                _decay_item("R-B2", "BLUE", "ALTAY", 0.88),
                _decay_item("R-K1", "BLACK", "ALTAY", 0.95),
                _decay_item("R-K2", "BLACK", "JILIN", 0.87),
                _decay_item("R-P1", "PARK", "CHONGLI", 0.85),
            ]
            intents = {r.resort_id: r.snowpack_quality_score for r in pool}
            slate = div.diversify(pool, intents, snap, ledger, top_k=6)
            self.assertEqual(slate.status_code, "OK")
            self.assertTrue(slate.quota_conservation_ok)
            self.assertEqual(sum(slate.actual_tier_counts.values()), 6)
            self.assertEqual(slate.actual_tier_counts, slate.target_quotas)

    def test_quantile_calibration_invariant_to_1000x_scaling(self) -> None:
        """multiplying intent scores by 1000x leaves final diversified ranking identical."""
        with tempfile.TemporaryDirectory() as tmp:
            ledger, div, snap = self._make_ledger(tmp)
            pool = [
                _decay_item("R-1", "GREEN", "JILIN", 0.82),
                _decay_item("R-2", "BLUE", "CHONGLI", 0.91),
                _decay_item("R-3", "BLACK", "ALTAY", 0.94),
                _decay_item("R-4", "PARK", "SICHUAN", 0.78),
            ]
            intents_normal = {"R-1": 0.4, "R-2": 0.7, "R-3": 0.9, "R-4": 0.6}
            intents_scaled = {k: v * 1000.0 for k, v in intents_normal.items()}
            s1 = div.diversify(pool, intents_normal, snap, ledger, top_k=4)
            s2 = div.diversify(pool, intents_scaled, snap, ledger, top_k=4)
            self.assertEqual([i.resort_id for i in s1.items], [i.resort_id for i in s2.items])

    def test_ips_bonus_lifts_underexposed_resort_on_tied_quantiles(self) -> None:
        """higher IPS weight lifts deep-slot resort over top-slot resort at equal quality."""
        with tempfile.TemporaryDirectory() as tmp:
            ledger, div, snap = self._make_ledger(tmp)
            pool = [
                _decay_item("R-TOP", "BLUE", "CHONGLI", 0.80, ips_w=1.0),
                _decay_item("R-DEEP", "BLUE", "ALTAY", 0.80, ips_w=4.0),
            ]
            intents = {"R-TOP": 0.75, "R-DEEP": 0.75}
            slate = div.diversify(pool, intents, snap, ledger, top_k=2)
            self.assertEqual(slate.items[0].resort_id, "R-DEEP")

    def test_sliding_window_prevents_three_consecutive_same_tier(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ledger, div, snap = self._make_ledger(tmp)
            pool = [
                _decay_item("R-K1", "BLACK", "ALTAY", 0.99),
                _decay_item("R-K2", "BLACK", "JILIN", 0.98),
                _decay_item("R-K3", "BLACK", "CHONGLI", 0.97),
                _decay_item("R-B1", "BLUE", "SICHUAN", 0.70),
                _decay_item("R-G1", "GREEN", "BEIJING", 0.65),
            ]
            intents = {r.resort_id: r.snowpack_quality_score for r in pool}
            slate = div.diversify(pool, intents, snap, ledger, top_k=5)
            tiers = [item.dominant_tier for item in slate.items]
            for i in range(len(tiers) - 2):
                self.assertFalse(tiers[i] == tiers[i + 1] == tiers[i + 2])

    def test_empty_eligible_resorts_returns_no_eligible(self) -> None:
        """empty eligible pool produces NO_ELIGIBLE_RESORTS with conservation valid."""
        with tempfile.TemporaryDirectory() as tmp:
            ledger, div, snap = self._make_ledger(tmp)
            slate = div.diversify([], {}, snap, ledger, top_k=5)
            self.assertEqual(slate.status_code, "NO_ELIGIBLE_RESORTS")
            self.assertEqual(slate.items, ())
            self.assertTrue(slate.quota_conservation_ok)

    def test_quantile_calibrate_handles_ties(self) -> None:
        q = PisteTierDiversifyService.quantile_calibrate({"A": 2.0, "B": 2.0, "C": 8.0})
        self.assertAlmostEqual(q["A"], q["B"], places=9)
        self.assertGreater(q["C"], q["A"])

    def test_night_urgency_fused_rank_near_close_beats_far_at_equal_snow(self) -> None:
        """At equal snowpack quality, the resort closer to night close ranks first."""
        with tempfile.TemporaryDirectory() as tmp:
            ledger, div, snap = self._make_ledger(tmp)
            pool = [
                _decay_item("R-FAR", "GREEN", "JILIN", 0.80, night_urgency_norm=0.10),
                _decay_item("R-NEAR", "BLACK", "ALTAY", 0.80, night_urgency_norm=1.00),
            ]
            intents = {r.resort_id: 0.6 for r in pool}
            slate = div.diversify(pool, intents, snap, ledger, top_k=2)
            self.assertEqual(slate.items[0].resort_id, "R-NEAR")
            near = slate.items[0]
            self.assertGreater(near.night_urgency_contribution, 0.0)

    def test_congested_resort_never_precedes_equal_quality_flowing_resort(self) -> None:
        """A resort with <25% lifts open or >30 min queue cannot outrank an equal-quality flowing one."""
        with tempfile.TemporaryDirectory() as tmp:
            ledger, div, snap = self._make_ledger(tmp)
            pool = [
                _decay_item("R-FLOW", "BLUE", "JILIN", 0.90),
                _decay_item("R-JAM", "BLUE", "ALTAY", 0.90, capacity_penalty=0.6, open_lift_ratio=0.10, queue_wait_min=48),
            ]
            intents = {r.resort_id: 0.9 for r in pool}
            slate = div.diversify(pool, intents, snap, ledger, top_k=2)
            self.assertEqual(slate.items[0].resort_id, "R-FLOW")
            jam = next(i for i in slate.items if i.resort_id == "R-JAM")
            self.assertTrue(jam.congestion_impeded)
            self.assertGreater(jam.congestion_contribution, 0.0)

    def test_contributions_reconcile_per_resort(self) -> None:
        """Every resort's final score equals base + night urgency - congestion and reconciles."""
        with tempfile.TemporaryDirectory() as tmp:
            ledger, div, snap = self._make_ledger(tmp)
            pool = [
                _decay_item("R-1", "GREEN", "JILIN", 0.88, night_urgency_norm=0.7, queue_wait_min=25),
                _decay_item("R-2", "BLUE", "ALTAY", 0.92, capacity_penalty=0.2, queue_wait_min=40),
            ]
            intents = {r.resort_id: r.snowpack_quality_score for r in pool}
            slate = div.diversify(pool, intents, snap, ledger, top_k=2)
            self.assertTrue(slate.contribution_reconciliation_ok)
            for item in slate.items:
                self.assertIsNotNone(item.base_utility)
                expected = item.base_utility + item.night_urgency_contribution - item.congestion_contribution
                self.assertAlmostEqual(expected, item.rerank_score, places=9)
                self.assertGreaterEqual(item.night_urgency_contribution, 0.0)
                self.assertGreaterEqual(item.congestion_contribution, 0.0)

    def test_fused_contributions_invariant_to_1000x_intent_scaling(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ledger, div, snap = self._make_ledger(tmp)
            pool = [
                _decay_item("R-1", "GREEN", "JILIN", 0.86, night_urgency_norm=0.5),
                _decay_item("R-2", "BLUE", "ALTAY", 0.93, queue_wait_min=38),
            ]
            base_intents = {"R-1": 0.35, "R-2": 0.88}
            s1 = div.diversify(pool, base_intents, snap, ledger, top_k=2)
            s2 = div.diversify(pool, {k: v * 1000.0 for k, v in base_intents.items()}, snap, ledger, top_k=2)
            self.assertEqual([i.resort_id for i in s1.items], [i.resort_id for i in s2.items])
            self.assertEqual(
                [round(i.night_urgency_contribution, 9) for i in s1.items],
                [round(i.night_urgency_contribution, 9) for i in s2.items],
            )
            self.assertEqual(
                [round(i.congestion_contribution, 9) for i in s1.items],
                [round(i.congestion_contribution, 9) for i in s2.items],
            )


if __name__ == "__main__":
    unittest.main()
