"""Unit tests for pass_intent_ranker."""

from __future__ import annotations

import json
import math
from pathlib import Path
import unittest

from ski_resort_rank.lift_capacity_fence import ResortTelemetry
from ski_resort_rank.pass_intent_ranker import PassIntentRankerService
from ski_resort_rank.slope_feature_mixer import SkiQueryContext, SlopeFeatureMixerService

SEED_PATH = Path(__file__).resolve().parents[1] / "sample_data/resort_inventory_seed.json"
CFG_PATH = Path(__file__).resolve().parents[1] / "configs/ski_rank_policy.json"


class TestPassIntentRanker(unittest.TestCase):
    def _setup(self):
        cfg = json.loads(CFG_PATH.read_text(encoding="utf-8"))
        resorts = [ResortTelemetry.from_dict(r) for r in json.loads(SEED_PATH.read_text(encoding="utf-8"))["resorts"]]
        mixer = SlopeFeatureMixerService(cfg["feature_mixer"])
        ranker = PassIntentRankerService(cfg["intent_ranker"])
        return mixer, ranker, resorts

    def test_pass_and_tier_matching_ranks_relevant_resorts_high(self) -> None:
        mixer, ranker, resorts = self._setup()
        ctx = SkiQueryContext(pass_intent="EPIC", skill_tier="BLACK", season_month=12)
        batch = mixer.build_batch(resorts, ctx)
        out = ranker.rank(batch.frames, {r.resort_id: r for r in resorts}, ctx)
        self.assertEqual(out.status_code, "OK")
        self.assertEqual(out.decision_label, "ACCEPT")
        self.assertEqual(out.candidates[0].resort_id, "RES-JILIN-BEIDAHU")

    def test_extreme_logits_logsumexp_and_softmax_no_nan(self) -> None:
        """extreme ±500 logits remain finite and normalized under safe_logsumexp/softmax."""
        lse = PassIntentRankerService.safe_logsumexp([500.0, 498.0, -500.0])
        self.assertTrue(math.isfinite(lse))
        probs = PassIntentRankerService.safe_softmax([500.0, -500.0], temperature=1.0)
        self.assertAlmostEqual(sum(probs), 1.0, places=9)
        self.assertAlmostEqual(probs[0], 1.0, places=9)
        self.assertAlmostEqual(PassIntentRankerService.calibrate_single_logit(-800.0), 0.0, places=9)

    def test_single_weak_candidate_rejected_by_free_energy_gate(self) -> None:
        """single weak mismatch resort gets softmax=1.0 but is rejected by OOD energy gate."""
        mixer, ranker, resorts = self._setup()
        weak_raw = resorts[7].to_dict()  # low snow, mismatch pass & tier
        weak_raw["fresh_snow_24h_cm"] = 0.0
        weak_raw["snow_base_cm"] = 5.0
        weak_raw["groomed_ratio"] = 0.1
        weak_raw["open_lifts"] = 1
        weak_raw["total_lifts"] = 8
        weak = ResortTelemetry.from_dict(weak_raw)
        ctx = SkiQueryContext(pass_intent="EPIC", skill_tier="BLACK", season_month=12)
        batch = mixer.build_batch([weak], ctx)
        out = ranker.rank(batch.frames, {weak.resort_id: weak}, ctx)
        self.assertEqual(out.status_code, "OOD_LOW_EVIDENCE")
        self.assertEqual(out.decision_label, "REJECT_OOD_LOW_EVIDENCE")
        self.assertTrue(out.candidates[0].ood_rejected)
        self.assertAlmostEqual(out.candidates[0].slate_probability, 1.0, places=6)

    def test_ips_propensity_weight_increases_for_deeper_slots(self) -> None:
        """hidden-gem resort at slot 8 receives stronger IPS weight than slot 1."""
        mixer, ranker, resorts = self._setup()
        ctx = SkiQueryContext(pass_intent="SEASON_ALL", skill_tier="BLACK", season_month=12)
        batch = mixer.build_batch(resorts, ctx)
        out = ranker.rank(batch.frames, {r.resort_id: r for r in resorts}, ctx)
        by_id = {c.resort_id: c for c in out.candidates}
        self.assertGreater(
            by_id["RES-XINJIANG-KEKETUOHAI"].ips_weight,
            by_id["RES-CHONGLI-WANLONG"].ips_weight,
        )

    def test_batch_invariance_single_vs_padded_batch(self) -> None:
        """scoring a resort alone (batch=1) equals scoring inside padded batch=8 (<1e-9)."""
        mixer, ranker, resorts = self._setup()
        target = resorts[3]
        ctx = SkiQueryContext(pass_intent="EPIC", skill_tier="BLACK", season_month=1, night_preference=True)

        f1 = mixer.build_batch([target], ctx)
        o1 = ranker.rank(f1.frames, {target.resort_id: target}, ctx)

        padded = [target] + resorts[:7]
        masks = [True, True, False, True, False, False, False, True]
        f8 = mixer.build_batch(padded, ctx, masks=masks)
        o8 = ranker.rank(f8.frames, {r.resort_id: r for r in padded}, ctx)

        c1 = o1.candidates[0]
        c8 = next(c for c in o8.candidates if c.resort_id == target.resort_id)
        self.assertAlmostEqual(c1.raw_logit, c8.raw_logit, places=9)
        self.assertAlmostEqual(c1.calibrated_score, c8.calibrated_score, places=9)

    def test_empty_valid_frames_returns_reject_ood(self) -> None:
        _, ranker, resorts = self._setup()
        ctx = SkiQueryContext(pass_intent="LOCAL_DAY", skill_tier="BLUE", season_month=12)
        out = ranker.rank([], {r.resort_id: r for r in resorts}, ctx)
        self.assertEqual(out.status_code, "NO_VALID_CANDIDATES")
        self.assertEqual(out.decision_label, "REJECT_OOD")


if __name__ == "__main__":
    unittest.main()
