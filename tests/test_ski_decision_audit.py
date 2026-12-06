"""Unit tests for ski_decision_audit."""

from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

from ski_resort_rank.core import ContributionReconciliationError, ResortStateDB
from ski_resort_rank.piste_tier_diversify.contracts import DiversifiedRankItem, DiversifiedSlate
from ski_resort_rank.ski_decision_audit import SkiDecisionAuditService
from ski_resort_rank.ski_decision_audit.audit_journal import (
    reconcile_contributions,
    reconcile_ranked_dicts,
)


class TestSkiDecisionAudit(unittest.TestCase):
    def _sample_slate(self) -> DiversifiedSlate:
        return DiversifiedSlate(
            status_code="OK",
            quota_version=1,
            requested_top_k=4,
            target_quotas={"GREEN": 1, "BLUE": 2, "BLACK": 1, "PARK": 0},
            actual_tier_counts={"GREEN": 1, "BLUE": 2, "BLACK": 1, "PARK": 0},
            quota_conservation_ok=True,
            items=(
                DiversifiedRankItem(1, "RES-1", "BLUE", "CHONGLI", 0.95, 0.9, 0.9, True),
                DiversifiedRankItem(2, "RES-2", "BLACK", "ALTAY", 0.91, 0.8, 0.95, True),
                DiversifiedRankItem(3, "RES-3", "GREEN", "JILIN", 0.85, 0.85, 0.8, True),
                DiversifiedRankItem(4, "RES-4", "BLUE", "JILIN", 0.82, 0.75, 0.85, True),
            ),
        )

    def test_record_and_fetch_history_from_wal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = ResortStateDB(Path(tmp) / "ski.db")
            audit = SkiDecisionAuditService(db)
            rec = audit.record("REQ-SKI-1", 1, 1, "LOCAL_DAY", "BLUE", self._sample_slate(), [], ["RES-1", "RES-2"])
            self.assertGreater(rec.audit_id, 0)
            self.assertTrue(rec.conservation_ok)
            fetched = audit.fetch_history(request_id="REQ-SKI-1")
            self.assertEqual(len(fetched), 1)
            self.assertEqual(fetched[0].decision_hash, rec.decision_hash)

    def test_empty_relevance_returns_safe_none_ndcg_without_zero_division(self) -> None:
        """empty relevant_resorts produces NO_POSITIVE_RELEVANCE and None NDCG/HitRate."""
        metrics = SkiDecisionAuditService.compute_metrics(self._sample_slate(), rejected_count=1, relevant_resorts=[])
        self.assertEqual(metrics.relevance_status, "NO_POSITIVE_RELEVANCE")
        self.assertIsNone(metrics.ndcg_at_k)
        self.assertIsNone(metrics.hit_rate_at_k)
        self.assertGreater(metrics.tier_entropy, 1.0)

    def test_empty_slate_returns_zero_entropy(self) -> None:
        """completely empty slate returns 0.0 tier_entropy cleanly."""
        empty_slate = DiversifiedSlate("NO_ELIGIBLE_RESORTS", 1, 4, {}, {}, True, ())
        metrics = SkiDecisionAuditService.compute_metrics(empty_slate, rejected_count=2, relevant_resorts=[])
        self.assertEqual(metrics.tier_entropy, 0.0)
        self.assertEqual(metrics.selected_count, 0)

    def test_ndcg_and_hit_rate_perfect_match(self) -> None:
        metrics = SkiDecisionAuditService.compute_metrics(self._sample_slate(), 0, ["RES-1", "RES-2"])
        self.assertEqual(metrics.relevance_status, "OK")
        self.assertAlmostEqual(metrics.ndcg_at_k or 0.0, 1.0, places=6)
        self.assertAlmostEqual(metrics.hit_rate_at_k or 0.0, 1.0, places=6)

    def test_atomic_export_writes_valid_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = ResortStateDB(Path(tmp) / "ski.db")
            audit = SkiDecisionAuditService(db)
            rec = audit.record("REQ-DUMP", 1, 1, "EPIC", "BLACK", self._sample_slate(), [])
            out_file = Path(tmp) / "dumps/ski_audit.json"
            written = audit.export_atomic([rec], out_file)
            self.assertTrue(written.is_file())
            doc = json.loads(written.read_text(encoding="utf-8"))
            self.assertEqual(doc["record_count"], 1)

    def _fused_slate(self) -> DiversifiedSlate:
        base, night, cong = 0.60, 0.12, 0.05
        return DiversifiedSlate(
            status_code="OK",
            quota_version=1,
            requested_top_k=2,
            target_quotas={"GREEN": 1, "BLUE": 1},
            actual_tier_counts={"GREEN": 1, "BLUE": 1},
            quota_conservation_ok=True,
            items=(
                DiversifiedRankItem(
                    1, "RES-FUSED-1", "GREEN", "JILIN", base + night - cong, 0.9, 0.8, True,
                    base_utility=base,
                    night_urgency_contribution=night,
                    congestion_contribution=cong,
                    congestion_norm=0.2,
                    congestion_impeded=False,
                ),
                DiversifiedRankItem(2, "RES-FUSED-2", "BLUE", "ALTAY", 0.55, 0.8, 0.7, True),
            ),
        )

    def test_fused_slate_contributions_reconcile_and_persist(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = ResortStateDB(Path(tmp) / "ski.db")
            audit = SkiDecisionAuditService(db)
            rec = audit.record("REQ-FUSE", 1, 1, "NIGHT_PASS", "GREEN", self._fused_slate(), [])
            self.assertTrue(rec.contribution_reconciliation_ok)
            self.assertEqual(rec.contribution_mismatch_ids, ())
            fetched = audit.fetch_history(request_id="REQ-FUSE")[0]
            self.assertTrue(fetched.contribution_reconciliation_ok)
            item = fetched.ranked_items[0]
            self.assertAlmostEqual(
                item["base_utility"] + item["night_urgency_contribution"] - item["congestion_contribution"],
                item["rerank_score"],
                places=6,
            )

    def test_unreconciled_contribution_blocks_publication(self) -> None:
        """A slate whose per-resort decomposition does not add up must not be published."""
        with tempfile.TemporaryDirectory() as tmp:
            db = ResortStateDB(Path(tmp) / "ski.db")
            audit = SkiDecisionAuditService(db)
            # Simulate scale distortion: score no longer equals base + night - congestion.
            bad_base, night, cong = 0.60, 0.12, 0.05
            bad_score = 0.60 + night - cong + 0.30
            bad_item = DiversifiedRankItem(
                1, "RES-BAD", "GREEN", "JILIN", bad_score, 0.9, 0.8, True,
                base_utility=bad_base,
                night_urgency_contribution=night,
                congestion_contribution=cong,
            )
            bad_slate = DiversifiedSlate("OK", 1, 1, {"GREEN": 1}, {"GREEN": 1}, True, (bad_item,))
            ok, mismatch_ids = reconcile_contributions(bad_slate)
            ok2, mismatch_ids2 = reconcile_ranked_dicts([bad_item.to_dict()])
            self.assertFalse(ok)
            self.assertEqual(mismatch_ids, ("RES-BAD",))
            self.assertFalse(ok2)
            self.assertIn("RES-BAD", mismatch_ids2)

            with self.assertRaises(ContributionReconciliationError) as err:
                audit.record("REQ-BAD", 1, 1, "LOCAL_DAY", "GREEN", bad_slate, [])
            self.assertEqual(err.exception.mismatch_ids, ("RES-BAD",))
            # Nothing was published to the WAL audit log.
            self.assertEqual(audit.fetch_history(request_id="REQ-BAD"), [])

    def test_replay_verification_detects_identical_and_changed_slates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = ResortStateDB(Path(tmp) / "ski.db")
            audit = SkiDecisionAuditService(db)
            slate = self._sample_slate()
            rec = audit.record("REQ-REP", 1, 1, "LOCAL_DAY", "BLUE", slate, [])
            same = audit.verify_replay(rec, slate, [])
            self.assertTrue(same.hash_identical)

            alt_slate = DiversifiedSlate("OK", 2, 2, {"BLUE": 2}, {"BLUE": 2}, True, slate.items[:2])
            diff = audit.verify_replay(rec, alt_slate, [])
            self.assertFalse(diff.hash_identical)


if __name__ == "__main__":
    unittest.main()
