"""Deterministic lift safety fence precedence and WAL state repository."""

from __future__ import annotations

import json
from typing import Any, Sequence

from ..core import QuotaVersionConflict, ResortStateDB, hash_canonical_json, utc_now_iso
from .contracts import LiftFenceSnapshot, LiftRule, LiftSafetyDecision, ResortTelemetry

# Explicit deterministic priority hierarchy (order-independent across rules)
LIFT_RULE_SEVERITY: dict[str, tuple[int, bool, float]] = {
    "AVALANCHE_CLOSURE": (100, False, 1.0),
    "WIND_HOLD": (90, False, 1.0),
    "ZERO_LIFTS_OPEN": (85, False, 1.0),
    "NIGHT_CUTOFF": (75, False, 1.0),
    "LOW_LIFT_RATIO": (50, True, 0.35),
    "QUEUE_SATURATED": (40, True, 0.25),
}


def evaluate_resort_lift_safety(
    resort: ResortTelemetry,
    rules: Sequence[LiftRule],
    night_preference: bool,
    max_queue_wait_min: int = 35,
    min_open_lift_ratio: float = 0.25,
) -> LiftSafetyDecision:
    """Resolve simultaneous lift/weather/queue rules with deterministic priority."""
    triggered: list[tuple[int, bool, float, str, str]] = []

    for rule in rules:
        if rule.resort_id != resort.resort_id:
            continue
        sev, is_elig, pen = LIFT_RULE_SEVERITY.get(rule.rule_type, (45, rule.status != "CLOSED", 0.3))
        triggered.append((sev, is_elig, pen, rule.rule_type, rule.reason_code))

    if resort.open_lifts <= 0 or resort.total_lifts <= 0:
        sev, is_elig, pen = LIFT_RULE_SEVERITY["ZERO_LIFTS_OPEN"]
        triggered.append((sev, is_elig, pen, "ZERO_LIFTS_OPEN", "NO_OPERATING_LIFTS"))
    elif (resort.open_lifts / max(1, resort.total_lifts)) < min_open_lift_ratio:
        sev, is_elig, pen = LIFT_RULE_SEVERITY["LOW_LIFT_RATIO"]
        triggered.append((sev, is_elig, pen, "LOW_LIFT_RATIO", "PARTIAL_LIFT_CLOSURE"))

    if night_preference and (not resort.night_session_open or resort.hours_to_night_close <= 0.05):
        sev, is_elig, pen = LIFT_RULE_SEVERITY["NIGHT_CUTOFF"]
        triggered.append((sev, is_elig, pen, "NIGHT_CUTOFF", "NIGHT_SESSION_UNAVAILABLE"))

    if resort.queue_wait_min > max_queue_wait_min:
        sev, is_elig, pen = LIFT_RULE_SEVERITY["QUEUE_SATURATED"]
        triggered.append((sev, is_elig, pen, "QUEUE_SATURATED", "LIFT_QUEUE_CONGESTION"))

    if not triggered:
        return LiftSafetyDecision(
            resort_id=resort.resort_id,
            eligible=True,
            primary_rule="OPEN",
            severity_rank=0,
            reason_code="LIFT_OPS_NORMAL",
            matched_rules=(),
            capacity_penalty=0.0,
        )

    triggered.sort(key=lambda item: (-item[0], item[3], item[4]))
    top_sev, _, _, top_rule, top_reason = triggered[0]
    eligible = all(item[1] for item in triggered)
    total_penalty = min(1.0, sum(item[2] for item in triggered))
    unique_rules = tuple(dict.fromkeys(item[3] for item in triggered))
    return LiftSafetyDecision(
        resort_id=resort.resort_id,
        eligible=eligible,
        primary_rule=top_rule,
        severity_rank=top_sev,
        reason_code=top_reason,
        matched_rules=unique_rules,
        capacity_penalty=total_penalty,
    )


class LiftFenceRepository:
    """SQLite WAL repository for lift capacity rules and resort inventory."""

    POINTER_KEY = "lift_fence"

    def __init__(self, db: ResortStateDB) -> None:
        self.db = db

    def bootstrap(
        self,
        resorts: Sequence[dict[str, Any]],
        lift_rules: Sequence[dict[str, Any]],
        initial_version: int = 1,
    ) -> LiftFenceSnapshot:
        with self.db.run_locked_transaction() as conn:
            ptr = conn.execute(
                "SELECT active_version FROM policy_pointers WHERE pointer_name = ?;",
                (self.POINTER_KEY,),
            ).fetchone()
            if ptr is not None:
                return self._load_version(conn, int(ptr["active_version"]))

            resort_objs = tuple(ResortTelemetry.from_dict(r) for r in resorts)
            rule_objs = tuple(LiftRule.from_dict(r) for r in lift_rules)
            checksum = self._compute_checksum(resort_objs, rule_objs)
            now = utc_now_iso()
            conn.execute(
                """
                INSERT INTO lift_fence_versions(version, checksum, rules_json, resorts_json, author, created_at_utc)
                VALUES (?, ?, ?, ?, ?, ?);
                """,
                (
                    initial_version,
                    checksum,
                    json.dumps([r.to_dict() for r in rule_objs], ensure_ascii=False, sort_keys=True),
                    json.dumps([r.to_dict() for r in resort_objs], ensure_ascii=False, sort_keys=True),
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
            return LiftFenceSnapshot(
                version=initial_version,
                checksum=checksum,
                resorts=resort_objs,
                lift_rules=rule_objs,
                author="seed_bootstrap",
                created_at_utc=now,
            )

    @staticmethod
    def _compute_checksum(resorts: Sequence[ResortTelemetry], rules: Sequence[LiftRule]) -> str:
        payload = {
            "resorts": sorted((r.to_dict() for r in resorts), key=lambda d: d["resort_id"]),
            "lift_rules": sorted((r.to_dict() for r in rules), key=lambda d: (d["resort_id"], d["rule_id"])),
        }
        return hash_canonical_json(payload)

    def _load_version(self, conn: Any, version: int) -> LiftFenceSnapshot:
        row = conn.execute(
            """
            SELECT version, checksum, rules_json, resorts_json, author, created_at_utc
            FROM lift_fence_versions
            WHERE version = ?;
            """,
            (version,),
        ).fetchone()
        if row is None:
            raise KeyError(f"Lift fence version {version} not found")
        return LiftFenceSnapshot(
            version=int(row["version"]),
            checksum=str(row["checksum"]),
            resorts=tuple(ResortTelemetry.from_dict(d) for d in json.loads(row["resorts_json"])),
            lift_rules=tuple(LiftRule.from_dict(d) for d in json.loads(row["rules_json"])),
            author=str(row["author"]),
            created_at_utc=str(row["created_at_utc"]),
        )

    def active_snapshot(self) -> LiftFenceSnapshot:
        with self.db.read_session() as conn:
            ptr = conn.execute(
                "SELECT active_version FROM policy_pointers WHERE pointer_name = ?;",
                (self.POINTER_KEY,),
            ).fetchone()
            if ptr is None:
                raise RuntimeError("Lift fence repository not bootstrapped")
            return self._load_version(conn, int(ptr["active_version"]))

    def publish_rules(
        self,
        expected_version: int,
        author: str,
        lift_rules: Sequence[LiftRule],
        resorts: Sequence[ResortTelemetry] | None = None,
    ) -> LiftFenceSnapshot:
        with self.db.run_locked_transaction() as conn:
            ptr = conn.execute(
                "SELECT active_version FROM policy_pointers WHERE pointer_name = ?;",
                (self.POINTER_KEY,),
            ).fetchone()
            if ptr is None:
                raise RuntimeError("Lift fence repository not bootstrapped")
            current_ver = int(ptr["active_version"])
            if expected_version != current_ver:
                raise QuotaVersionConflict("lift_fence", expected_version, current_ver)

            prev = self._load_version(conn, current_ver)
            next_resorts = tuple(resorts) if resorts is not None else prev.resorts
            next_rules = tuple(lift_rules)
            next_ver = current_ver + 1
            checksum = self._compute_checksum(next_resorts, next_rules)
            now = utc_now_iso()
            conn.execute(
                """
                INSERT INTO lift_fence_versions(version, checksum, rules_json, resorts_json, author, created_at_utc)
                VALUES (?, ?, ?, ?, ?, ?);
                """,
                (
                    next_ver,
                    checksum,
                    json.dumps([r.to_dict() for r in next_rules], ensure_ascii=False, sort_keys=True),
                    json.dumps([r.to_dict() for r in next_resorts], ensure_ascii=False, sort_keys=True),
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
            return LiftFenceSnapshot(
                version=next_ver,
                checksum=checksum,
                resorts=next_resorts,
                lift_rules=next_rules,
                author=author,
                created_at_utc=now,
            )
