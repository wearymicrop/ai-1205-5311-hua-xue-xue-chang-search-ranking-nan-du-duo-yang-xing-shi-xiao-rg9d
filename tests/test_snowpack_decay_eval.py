"""Unit tests for snowpack_decay_eval."""

from __future__ import annotations

import json
import math
from pathlib import Path
import tempfile
import unittest

from ski_resort_rank.core import ResortStateDB
from ski_resort_rank.lift_capacity_fence import LiftCapacityFenceService, ResortTelemetry
from ski_resort_rank.pass_intent_ranker import PassIntentRankerService
from ski_resort_rank.resort_slot_ledger import ResortSlotLedgerService
from ski_resort_rank.slope_feature_mixer import SkiQueryContext, SlopeFeatureMixerService
from ski_resort_rank.snowpack_decay_eval import SnowpackDecayEvalService

SEED_PATH = Path(__file__).resolve().parents[1] / "sample_data/resort_inventory_seed.json"
CFG_PATH = Path(__file__).resolve().parents[1] / "configs/ski_rank_policy.json"


class TestSnowpackDecayEval(unittest.TestCase):
    def _build_env(self, tmp_dir: str):
        cfg = json.loads(CFG_PATH.read_text(encoding="utf-8"))
        seed = json.loads(SEED_PATH.read_text(encoding="utf-8"))
        db = ResortStateDB(Path(tmp_dir) / "ski.db")
        lift_svc = LiftCapacityFenceService(db, cfg["lift_fence"])
        slot_svc = ResortSlotLedgerService(db)
        q_snap = slot_svc.bootstrap(seed["tier_shares"], cfg["snowpack_decay"])
        l_snap = lift_svc.bootstrap(seed["resorts"], seed["lift_rules"])
        mixer = SlopeFeatureMixerService(cfg["feature_mixer"])
        ranker = PassIntentRankerService(cfg["intent_ranker"])
        decay = SnowpackDecayEvalService(cfg["snowpack_decay"])
        return lift_svc, slot_svc, mixer, ranker, decay, q_snap, l_snap

    def test_above_freezing_melt_decays_snowpack_quality(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            _, _, _, _, decay_svc, _, _ = self._build_env(tmp)
            cold_factor, cold_q = decay_svc.single_decay(ambient_temp_c=-8.0, hours_since_grooming=12.0, fresh_snow_24h_cm=15.0)
            warm_factor, warm_q = decay_svc.single_decay(ambient_temp_c=5.5, hours_since_grooming=12.0, fresh_snow_24h_cm=15.0)
            self.assertAlmostEqual(cold_factor, 1.0, places=9)
            self.assertLess(warm_factor, 0.25)
            self.assertGreater(cold_q, warm_q)

    def test_extreme_melt_duration_underflow_clamped(self) -> None:
        """extreme melt exponent clamps safely at min_exp_exponent without NaN or OverflowError."""
        with tempfile.TemporaryDirectory() as tmp:
            _, _, _, _, decay_svc, _, _ = self._build_env(tmp)
            factor, quality = decay_svc.single_decay(ambient_temp_c=45.0, hours_since_grooming=5000.0)
            self.assertTrue(math.isfinite(factor))
            self.assertGreater(factor, 0.0)
            self.assertAlmostEqual(factor, math.exp(-60.0), places=30)
            self.assertGreater(quality, 0.0)

    def test_night_session_urgency_boost_favors_closing_floodlit_resort(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lift_svc, _, mixer, ranker, decay_svc, q_snap, l_snap = self._build_env(tmp)
            ctx_night = SkiQueryContext(pass_intent="NIGHT_PASS", skill_tier="GREEN", season_month=1, night_preference=True)
            resorts_by_id = {r.resort_id: r for r in l_snap.resorts}
            f_batch = mixer.build_batch(l_snap.resorts, ctx_night)
            fine = ranker.rank(f_batch.frames, resorts_by_id, ctx_night)
            lift_dec = lift_svc.evaluate_all(l_snap.resorts, l_snap, night_preference=True)
            d_batch = decay_svc.evaluate(fine.candidates, resorts_by_id, lift_dec, q_snap, l_snap.version, ctx_night)
            self.assertEqual(d_batch.status_code, "OK")
            songhua = next(r for r in d_batch.eligible_resorts if r.resort_id == "RES-JILIN-SONGHUA")
            self.assertGreater(songhua.night_urgency_boost, 0.2)

    def test_empty_fine_candidates_returns_explicit_status(self) -> None:
        """empty fine-rank candidate list returns EMPTY_FINE_CANDIDATES cleanly."""
        with tempfile.TemporaryDirectory() as tmp:
            _, _, _, _, decay_svc, q_snap, l_snap = self._build_env(tmp)
            ctx = SkiQueryContext(pass_intent="LOCAL_DAY", skill_tier="BLUE", season_month=12)
            out = decay_svc.evaluate([], {}, {}, q_snap, l_snap.version, ctx)
            self.assertEqual(out.status_code, "EMPTY_FINE_CANDIDATES")
            self.assertEqual(out.eligible_resorts, ())

    def test_batch_invariance_decay_score_single_vs_batch(self) -> None:
        """snowpack quality and combined utility are strictly invariant to batch size."""
        with tempfile.TemporaryDirectory() as tmp:
            lift_svc, _, mixer, ranker, decay_svc, q_snap, l_snap = self._build_env(tmp)
            target = l_snap.resorts[4]
            ctx = SkiQueryContext(pass_intent="NIGHT_PASS", skill_tier="GREEN", season_month=12, night_preference=True)

            f1 = mixer.build_batch([target], ctx)
            o1 = ranker.rank(f1.frames, {target.resort_id: target}, ctx)
            l1 = lift_svc.evaluate_all([target], l_snap, night_preference=True)
            d1 = decay_svc.evaluate(o1.candidates, {target.resort_id: target}, l1, q_snap, l_snap.version, ctx)

            all_r = list(l_snap.resorts)
            rmap = {r.resort_id: r for r in all_r}
            f_all = mixer.build_batch(all_r, ctx)
            o_all = ranker.rank(f_all.frames, rmap, ctx)
            l_all = lift_svc.evaluate_all(all_r, l_snap, night_preference=True)
            d_all = decay_svc.evaluate(o_all.candidates, rmap, l_all, q_snap, l_snap.version, ctx)

            s1 = d1.eligible_resorts[0]
            s_all = next(r for r in d_all.eligible_resorts if r.resort_id == target.resort_id)
            self.assertAlmostEqual(s1.melt_decay_factor, s_all.melt_decay_factor, places=9)
            self.assertAlmostEqual(s1.snowpack_quality_score, s_all.snowpack_quality_score, places=9)
            self.assertAlmostEqual(s1.combined_utility, s_all.combined_utility, places=9)

    def test_wal_decay_param_update_changes_evaluated_decay_scores(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lift_svc, slot_svc, mixer, ranker, decay_svc, q_v1, l_snap = self._build_env(tmp)
            ctx = SkiQueryContext(pass_intent="LOCAL_DAY", skill_tier="GREEN", season_month=12)
            yunfeng = next(r for r in l_snap.resorts if r.resort_id == "RES-HEBEI-YUNFENG")
            rmap = {yunfeng.resort_id: yunfeng}
            f = mixer.build_batch([yunfeng], ctx)
            o = ranker.rank(f.frames, rmap, ctx)
            l = lift_svc.evaluate_all([yunfeng], l_snap)
            d1 = decay_svc.evaluate(o.candidates, rmap, l, q_v1, l_snap.version, ctx)

            q_v2 = slot_svc.publish_policy(
                expected_version=1,
                author="snow_ops",
                tier_shares=q_v1.tier_shares,
                decay_params={**q_v1.decay_params, "melt_rate_per_deg_hour": 0.12},
            )
            d2 = decay_svc.evaluate(o.candidates, rmap, l, q_v2, l_snap.version, ctx)
            self.assertLess(d2.eligible_resorts[0].melt_decay_factor, d1.eligible_resorts[0].melt_decay_factor)


if __name__ == "__main__":
    unittest.main()
