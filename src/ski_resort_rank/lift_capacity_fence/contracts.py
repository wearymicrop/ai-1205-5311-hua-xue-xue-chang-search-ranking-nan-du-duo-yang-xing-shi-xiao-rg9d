"""Data contracts for ski resort inventory, lift rules, and safety fence decisions."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ResortTelemetry:
    """Real-time snowpack, elevation, lift, and exposure telemetry for a ski resort."""

    resort_id: str
    name: str
    region: str
    dominant_tier: str
    supported_tiers: tuple[str, ...]
    accepted_passes: tuple[str, ...]
    base_elevation_m: float
    summit_elevation_m: float
    fresh_snow_24h_cm: float
    snow_base_cm: float
    ambient_temp_c: float
    hours_since_grooming: float
    groomed_ratio: float
    snowmaking_active: bool
    night_session_open: bool
    hours_to_night_close: float
    open_lifts: int
    total_lifts: int
    queue_wait_min: int
    historical_slot: int
    historical_clicks: int
    historical_impressions: int

    @classmethod
    def from_dict(cls, raw: dict) -> "ResortTelemetry":
        return cls(
            resort_id=str(raw["resort_id"]),
            name=str(raw["name"]),
            region=str(raw["region"]).upper(),
            dominant_tier=str(raw["dominant_tier"]).upper(),
            supported_tiers=tuple(str(t).upper() for t in raw.get("supported_tiers", ())),
            accepted_passes=tuple(str(p).upper() for p in raw.get("accepted_passes", ())),
            base_elevation_m=float(raw["base_elevation_m"]),
            summit_elevation_m=float(raw["summit_elevation_m"]),
            fresh_snow_24h_cm=float(raw["fresh_snow_24h_cm"]),
            snow_base_cm=float(raw["snow_base_cm"]),
            ambient_temp_c=float(raw["ambient_temp_c"]),
            hours_since_grooming=float(raw["hours_since_grooming"]),
            groomed_ratio=float(raw["groomed_ratio"]),
            snowmaking_active=bool(raw["snowmaking_active"]),
            night_session_open=bool(raw["night_session_open"]),
            hours_to_night_close=float(raw["hours_to_night_close"]),
            open_lifts=int(raw["open_lifts"]),
            total_lifts=int(raw["total_lifts"]),
            queue_wait_min=int(raw["queue_wait_min"]),
            historical_slot=max(1, int(raw.get("historical_slot", 1))),
            historical_clicks=max(0, int(raw.get("historical_clicks", 0))),
            historical_impressions=max(0, int(raw.get("historical_impressions", 0))),
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "resort_id": self.resort_id,
            "name": self.name,
            "region": self.region,
            "dominant_tier": self.dominant_tier,
            "supported_tiers": list(self.supported_tiers),
            "accepted_passes": list(self.accepted_passes),
            "base_elevation_m": self.base_elevation_m,
            "summit_elevation_m": self.summit_elevation_m,
            "fresh_snow_24h_cm": self.fresh_snow_24h_cm,
            "snow_base_cm": self.snow_base_cm,
            "ambient_temp_c": self.ambient_temp_c,
            "hours_since_grooming": self.hours_since_grooming,
            "groomed_ratio": self.groomed_ratio,
            "snowmaking_active": self.snowmaking_active,
            "night_session_open": self.night_session_open,
            "hours_to_night_close": self.hours_to_night_close,
            "open_lifts": self.open_lifts,
            "total_lifts": self.total_lifts,
            "queue_wait_min": self.queue_wait_min,
            "historical_slot": self.historical_slot,
            "historical_clicks": self.historical_clicks,
            "historical_impressions": self.historical_impressions,
        }


@dataclass(frozen=True)
class LiftRule:
    """Operational safety or capacity rule targeting a ski resort."""

    rule_id: str
    resort_id: str
    rule_type: str
    status: str
    reason_code: str

    @classmethod
    def from_dict(cls, raw: dict) -> "LiftRule":
        return cls(
            rule_id=str(raw["rule_id"]),
            resort_id=str(raw["resort_id"]),
            rule_type=str(raw["rule_type"]).upper(),
            status=str(raw["status"]).upper(),
            reason_code=str(raw["reason_code"]).upper(),
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "rule_id": self.rule_id,
            "resort_id": self.resort_id,
            "rule_type": self.rule_type,
            "status": self.status,
            "reason_code": self.reason_code,
        }


@dataclass(frozen=True)
class LiftFenceSnapshot:
    """WAL-persisted lift capacity and resort telemetry snapshot."""

    version: int
    checksum: str
    resorts: tuple[ResortTelemetry, ...]
    lift_rules: tuple[LiftRule, ...]
    author: str
    created_at_utc: str


@dataclass(frozen=True)
class LiftSafetyDecision:
    """Deterministic lift safety evaluation for a single resort."""

    resort_id: str
    eligible: bool
    primary_rule: str
    severity_rank: int
    reason_code: str
    matched_rules: tuple[str, ...]
    capacity_penalty: float

    def to_dict(self) -> dict[str, object]:
        return {
            "resort_id": self.resort_id,
            "eligible": self.eligible,
            "primary_rule": self.primary_rule,
            "severity_rank": self.severity_rank,
            "reason_code": self.reason_code,
            "matched_rules": list(self.matched_rules),
            "capacity_penalty": round(self.capacity_penalty, 6),
        }
