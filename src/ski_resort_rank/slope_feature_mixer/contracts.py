"""Data contracts for slope terrain features and OOD validation."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class SkiQueryContext:
    """User ski pass, skill tier, and season query context."""

    pass_intent: str
    skill_tier: str
    season_month: int
    night_preference: bool = False
    top_k: int = 6


@dataclass(frozen=True)
class ResortFeatureFrame:
    """Batch-invariant normalized terrain and snowpack feature frame for one resort."""

    resort_id: str
    valid_mask: bool
    ood_rejected: bool
    ood_reason: str
    vertical_drop_norm: float
    fresh_snow_norm: float
    snow_depth_norm: float
    groomed_ratio: float
    pass_match_flag: float
    tier_match_flag: float
    lift_open_ratio: float
    night_ready_flag: float

    def to_dict(self) -> dict[str, object]:
        return {
            "resort_id": self.resort_id,
            "valid_mask": self.valid_mask,
            "ood_rejected": self.ood_rejected,
            "ood_reason": self.ood_reason,
            "vertical_drop_norm": round(self.vertical_drop_norm, 6),
            "fresh_snow_norm": round(self.fresh_snow_norm, 6),
            "snow_depth_norm": round(self.snow_depth_norm, 6),
            "groomed_ratio": round(self.groomed_ratio, 6),
            "pass_match_flag": self.pass_match_flag,
            "tier_match_flag": self.tier_match_flag,
            "lift_open_ratio": round(self.lift_open_ratio, 6),
            "night_ready_flag": self.night_ready_flag,
        }


@dataclass(frozen=True)
class SlopeFeatureBatch:
    """Feature extraction result separating valid frames from OOD rejections."""

    status_code: str
    frames: tuple[ResortFeatureFrame, ...] = field(default_factory=tuple)
    ood_rejections: tuple[dict[str, str], ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, object]:
        return {
            "status_code": self.status_code,
            "valid_count": sum(1 for f in self.frames if f.valid_mask and not f.ood_rejected),
            "ood_count": len(self.ood_rejections),
            "ood_rejections": list(self.ood_rejections),
        }
