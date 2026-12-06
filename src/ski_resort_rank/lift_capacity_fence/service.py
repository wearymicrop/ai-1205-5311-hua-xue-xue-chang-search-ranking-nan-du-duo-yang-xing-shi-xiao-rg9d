"""Public service facade for lift_capacity_fence."""

from __future__ import annotations

from typing import Any, Sequence

from ..core import ResortStateDB
from .capacity_guard import LiftFenceRepository, evaluate_resort_lift_safety
from .contracts import LiftFenceSnapshot, LiftRule, LiftSafetyDecision, ResortTelemetry


class LiftCapacityFenceService:
    """Manages versioned lift safety fences and evaluates resort eligibility."""

    def __init__(self, db: ResortStateDB, policy_cfg: dict[str, Any] | None = None) -> None:
        self._repo = LiftFenceRepository(db)
        cfg = policy_cfg or {}
        self.max_queue_wait_min = int(cfg.get("max_queue_wait_min", 35))
        self.min_open_lift_ratio = float(cfg.get("min_open_lift_ratio", 0.25))

    def bootstrap(
        self,
        resorts: Sequence[dict[str, Any]],
        lift_rules: Sequence[dict[str, Any]],
        initial_version: int = 1,
    ) -> LiftFenceSnapshot:
        return self._repo.bootstrap(resorts, lift_rules, initial_version=initial_version)

    def current_snapshot(self) -> LiftFenceSnapshot:
        return self._repo.active_snapshot()

    def publish_update(
        self,
        expected_version: int,
        author: str,
        lift_rules: Sequence[dict[str, Any]],
        resorts: Sequence[dict[str, Any]] | None = None,
    ) -> LiftFenceSnapshot:
        rules = tuple(LiftRule.from_dict(r) for r in lift_rules)
        resort_objs = tuple(ResortTelemetry.from_dict(r) for r in resorts) if resorts is not None else None
        return self._repo.publish_rules(
            expected_version=expected_version,
            author=author,
            lift_rules=rules,
            resorts=resort_objs,
        )

    def evaluate_all(
        self,
        resorts: Sequence[ResortTelemetry],
        snapshot: LiftFenceSnapshot,
        night_preference: bool = False,
    ) -> dict[str, LiftSafetyDecision]:
        return {
            r.resort_id: evaluate_resort_lift_safety(
                resort=r,
                rules=snapshot.lift_rules,
                night_preference=night_preference,
                max_queue_wait_min=self.max_queue_wait_min,
                min_open_lift_ratio=self.min_open_lift_ratio,
            )
            for r in resorts
        }
