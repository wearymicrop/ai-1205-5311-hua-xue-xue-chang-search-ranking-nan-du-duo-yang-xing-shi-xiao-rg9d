"""Unit tests for slope_feature_mixer."""

from __future__ import annotations

import json
import math
from pathlib import Path
import unittest

from ski_resort_rank.lift_capacity_fence import ResortTelemetry
from ski_resort_rank.slope_feature_mixer import SkiQueryContext, SlopeFeatureMixerService

SEED_PATH = Path(__file__).resolve().parents[1] / "sample_data/resort_inventory_seed.json"


class TestSlopeFeatureMixer(unittest.TestCase):
    def _load_resorts(self) -> list[ResortTelemetry]:
        doc = json.loads(SEED_PATH.read_text(encoding="utf-8"))
        return [ResortTelemetry.from_dict(r) for r in doc["resorts"]]

    def _policy_cfg(self) -> dict:
        cfg_path = Path(__file__).resolve().parents[1] / "configs/ski_rank_policy.json"
        return json.loads(cfg_path.read_text(encoding="utf-8"))["feature_mixer"]

    def test_valid_winter_resorts_produce_normalized_features(self) -> None:
        svc = SlopeFeatureMixerService(self._policy_cfg())
        resorts = self._load_resorts()
        ctx = SkiQueryContext(pass_intent="LOCAL_DAY", skill_tier="BLUE", season_month=12)
        batch = svc.build_batch(resorts, ctx)
        self.assertEqual(batch.status_code, "OK")
        self.assertEqual(len(batch.ood_rejections), 0)
        self.assertEqual(len(batch.frames), len(resorts))

    def test_off_season_month_rejected_as_ood(self) -> None:
        """summer season month=7 rejects outdoor ski resorts as OOD."""
        svc = SlopeFeatureMixerService(self._policy_cfg())
        resorts = self._load_resorts()[:3]
        ctx = SkiQueryContext(pass_intent="LOCAL_DAY", skill_tier="BLUE", season_month=7)
        batch = svc.build_batch(resorts, ctx)
        self.assertEqual(batch.status_code, "ALL_OOD_REJECTED")
        self.assertEqual(len(batch.ood_rejections), 3)
        self.assertIn("OOD_OFF_SEASON_MONTH_7", batch.ood_rejections[0]["reason"])

    def test_negative_elevation_and_hot_temp_rejected_as_ood(self) -> None:
        """below-min base elevation and 31C temperature trigger OOD_REJECTED."""
        svc = SlopeFeatureMixerService(self._policy_cfg())
        bad_raw = json.loads(SEED_PATH.read_text(encoding="utf-8"))["resorts"][0]
        bad_raw["resort_id"] = "RES-BAD-ELEV"
        bad_raw["base_elevation_m"] = -20.0
        bad_raw["summit_elevation_m"] = 60.0
        bad_raw["ambient_temp_c"] = 29.0
        bad_resort = ResortTelemetry.from_dict(bad_raw)
        ctx = SkiQueryContext(pass_intent="LOCAL_DAY", skill_tier="BLUE", season_month=12)
        frame = svc.build_single(bad_resort, ctx)
        self.assertTrue(frame.ood_rejected)
        self.assertEqual(frame.ood_reason, "OOD_ELEVATION_OUT_OF_RANGE")

    def test_non_finite_telemetry_rejected_as_ood(self) -> None:
        """NaN sensor telemetry is trapped as OOD_NON_FINITE_TELEMETRY."""
        svc = SlopeFeatureMixerService(self._policy_cfg())
        raw = json.loads(SEED_PATH.read_text(encoding="utf-8"))["resorts"][0]
        raw["fresh_snow_24h_cm"] = float("nan")
        nan_resort = ResortTelemetry.from_dict(raw)
        ctx = SkiQueryContext(pass_intent="LOCAL_DAY", skill_tier="BLUE", season_month=12)
        frame = svc.build_single(nan_resort, ctx)
        self.assertTrue(frame.ood_rejected)
        self.assertEqual(frame.ood_reason, "OOD_NON_FINITE_TELEMETRY")

    def test_batch_invariance_under_padding_masks(self) -> None:
        """single resort features match padded batch=8 masked features identically."""
        svc = SlopeFeatureMixerService(self._policy_cfg())
        resorts = self._load_resorts()
        target = resorts[3]
        ctx = SkiQueryContext(pass_intent="EPIC", skill_tier="BLACK", season_month=1, night_preference=True)

        single = svc.build_batch([target], ctx)
        padded_list = [target] + resorts[:5] + [resorts[0], resorts[1]]
        masks = [True, True, True, False, False, False, False, False]
        batched = svc.build_batch(padded_list, ctx, masks=masks)

        f1 = single.frames[0]
        f8 = batched.frames[0]
        self.assertEqual(f1.vertical_drop_norm, f8.vertical_drop_norm)
        self.assertEqual(f1.fresh_snow_norm, f8.fresh_snow_norm)
        self.assertEqual(f1.snow_depth_norm, f8.snow_depth_norm)
        self.assertFalse(batched.frames[4].valid_mask)
        self.assertTrue(math.isfinite(f8.vertical_drop_norm))

    def test_empty_resort_input_returns_explicit_status(self) -> None:
        """empty candidate input returns EMPTY_RESORT_INPUT without error."""
        svc = SlopeFeatureMixerService(self._policy_cfg())
        ctx = SkiQueryContext(pass_intent="LOCAL_DAY", skill_tier="BLUE", season_month=12)
        batch = svc.build_batch([], ctx)
        self.assertEqual(batch.status_code, "EMPTY_RESORT_INPUT")
        self.assertEqual(batch.frames, ())


if __name__ == "__main__":
    unittest.main()
