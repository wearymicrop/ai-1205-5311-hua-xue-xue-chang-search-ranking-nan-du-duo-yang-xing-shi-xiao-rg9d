# 系统契约与接口规范 (`SPEC.md`)

## 1. 模块依赖拓扑（严格 DAG）

系统由 7 个物理隔离的子包与 1 个共享 WAL 核心库（`core/resort_db.py`）组成，跨子包导入仅通过 `__init__.py`、`contracts.py` 与 `service.py`：

```text
lift_capacity_fence ──┬──▶ slope_feature_mixer ──▶ pass_intent_ranker ──┐
                      │                                                  ├──▶ snowpack_decay_eval ──▶ piste_tier_diversify ──▶ ski_decision_audit
resort_slot_ledger ───┴──────────────────────────────────────────────────┴─────────────────────────────────┘
```

## 2. WAL 版本与状态传播链路

1. `lift_capacity_fence` 与 `resort_slot_ledger` 各自在 SQLite WAL `BEGIN IMMEDIATE` 事务内校验 `expected_version`，写入新版缆车封闭规则、雪道难度配额及融雪超参。
2. `snowpack_decay_eval` 读取当前 `QuotaPolicySnapshot` 的融雪率与夜场提权窗口并结合 `LiftFenceSnapshot` 执行安全拦截与衰减评分。
3. `piste_tier_diversify` 按 `ResortSlotLedgerService.compute_quotas` 分配 `GREEN / BLUE / BLACK / PARK` 整数名额，确保 `sum(quotas) == top_k`。
4. `ski_decision_audit` 落盘最终排序单、OOD/封场剔除列表与配额守恒标志，支持原子 JSON 导出。

## 3. 核心数值与约束契约

- **OOD 边界**：`season_month` 须位于 `[10..12, 1..5]`；基础海拔 `>= 150m`、顶峰 `<= 5600m` 且 `summit > base`；所有浮点遥测必须满足 `math.isfinite`。
- **融雪指数衰减**：`decay = exp(clamp(-melt_rate * max(0, temp - melt_threshold) * hours, min_exp, max_exp))`。
- **最大余额配额**：`floor(share_i * K)` 后将余数 `K - sum(floor)` 按小数余额降序逐一分配，确保严格守恒。
- **批不变性**：特征缩放与精排打分均使用固定物理量纲，不依赖候选集均值/极值或 Padding 掩码长度。
- **终排贡献融合**：`rerank_score = base_utility + night_urgency_contribution - congestion_contribution`。夜场紧迫（闭场窗口内越近越高，上限 `night_urgency_weight`）与缆车拥堵（队列 20→30 分钟线性、开放比例低于 1/4 触发，上限 `congestion_weight`）均按固定物理锚点有界归一，融合后尺度不失真，且保持意图分 `1000x` 缩放不变性。
- **拥堵支配约束**：开放不足 1/4 或排队超 30 分钟的雪场，在同等雪质（分位数相等）下不得排在顺畅雪场之前。
- **审计对账闸门**：审计逐雪场核验贡献分解 `base + night - congestion == rerank_score`，任一对不上即抛出 `ContributionReconciliationError`（HTTP 409 `CONTRIBUTION_RECONCILIATION_FAILED`），不得落盘发布。

## 4. HTTP 端点与 CLI 子命令

HTTP 服务基于 `ThreadingHTTPServer`：

- `GET /healthz` / `GET /routes`
- `POST /api/v1/features/mix`
- `POST /api/v1/rank/intent`
- `POST /api/v1/snowpack/decay`
- `POST /api/v1/rank/execute`
- `GET /api/v1/quotas/active` / `POST /api/v1/quotas/publish`
- `POST /api/v1/lifts/publish`
- `GET /api/v1/audit/entries`

CLI 子命令：`demo`、`degraded`、`rank`、`publish-quota`、`audit-dump`、`serve`。
