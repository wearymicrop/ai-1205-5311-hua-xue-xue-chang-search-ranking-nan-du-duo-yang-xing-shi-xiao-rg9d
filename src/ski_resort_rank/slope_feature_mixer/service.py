"""Public service facade for slope_feature_mixer."""

from __future__ import annotations

from typing import Any, Sequence

from ..lift_capacity_fence.contracts import ResortTelemetry
from .contracts import ResortFeatureFrame, SkiQueryContext, SlopeFeatureBatch
from .feature_assembler import assemble_feature_batch, extract_single_resort_frame


class SlopeFeatureMixerService:
    """Extracts batch-invariant ski resort features and filters OOD telemetry."""

    def __init__(self, policy_cfg: dict[str, Any] | None = None) -> None:
        self.cfg = dict(policy_cfg or {})

    def build_batch(
        self,
        resorts: Sequence[ResortTelemetry],
        ctx: SkiQueryContext,
        masks: Sequence[bool] | None = None,
    ) -> SlopeFeatureBatch:
        status_code, frames, ood_rejections = assemble_feature_batch(
            resorts=resorts,
            ctx=ctx,
            cfg=self.cfg,
            masks=masks,
        )
        return SlopeFeatureBatch(
            status_code=status_code,
            frames=tuple(frames),
            ood_rejections=tuple(ood_rejections),
        )

    def build_single(self, resort: ResortTelemetry, ctx: SkiQueryContext) -> ResortFeatureFrame:
        return extract_single_resort_frame(resort, ctx, self.cfg, valid_mask=True)
