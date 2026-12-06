"""Public service facade for ski_decision_audit."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Sequence

from ..core import ResortStateDB
from ..piste_tier_diversify.contracts import DiversifiedSlate
from .audit_journal import SkiAuditLedgerStore, calculate_ranking_metrics
from .contracts import DecisionAuditRecord, RankingQualityMetrics, SlateReplayCheck


class SkiDecisionAuditService:
    """Provides WAL audit recording, conservation metrics, and atomic exports."""

    def __init__(self, db: ResortStateDB) -> None:
        self._store = SkiAuditLedgerStore(db)

    def record(
        self,
        request_id: str,
        quota_version: int,
        lift_version: int,
        pass_intent: str,
        skill_tier: str,
        slate: DiversifiedSlate,
        rejected_resorts: Sequence[dict[str, Any]],
        relevant_resorts: Sequence[str] = (),
    ) -> DecisionAuditRecord:
        return self._store.write_entry(
            request_id=request_id,
            quota_version=quota_version,
            lift_version=lift_version,
            pass_intent=pass_intent,
            skill_tier=skill_tier,
            slate=slate,
            rejected_resorts=rejected_resorts,
            relevant_resorts=relevant_resorts,
        )

    def fetch_history(self, request_id: str | None = None, limit: int = 50) -> list[DecisionAuditRecord]:
        return self._store.read_entries(request_id=request_id, limit=limit)

    def verify_replay(
        self,
        recorded: DecisionAuditRecord,
        replayed_slate: DiversifiedSlate,
        replayed_rejected: Sequence[dict[str, Any]],
    ) -> SlateReplayCheck:
        return self._store.verify_replay(recorded, replayed_slate, replayed_rejected)

    def export_atomic(self, records: Sequence[DecisionAuditRecord], dest_path: str | Path) -> Path:
        return self._store.dump_atomic(records, dest_path)

    @staticmethod
    def compute_metrics(
        slate: DiversifiedSlate,
        rejected_count: int,
        relevant_resorts: Sequence[str],
    ) -> RankingQualityMetrics:
        return calculate_ranking_metrics(slate, rejected_count, relevant_resorts)
