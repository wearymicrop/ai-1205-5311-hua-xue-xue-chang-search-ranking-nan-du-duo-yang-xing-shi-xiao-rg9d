# 系统设计文档 · 滑雪雪场搜索精排与难度多样性时效重排（`ski_resort_rank`）

## 1. 系统定位与架构概览

- 领域方向：`AI/ML - 搜索与推荐`
- 项目主题：滑雪雪场搜索精排与雪道难度多样性雪况时效重排（`ski_resort_rank`）
- 工程形态：纯 Python 3.11 标准库后端（CLI + `ThreadingHTTPServer` JSON API + SQLite WAL 持久化）
- 主业务对象与交付产物：雪友雪场推荐候选集 + 实时降雪温度窗口及雪道配额 → 受难度分级配额、化雪衰减与夜场时效约束的雪场终排单
- **运行与存储基线**：零第三方运行时依赖；持久化采用本地 SQLite WAL 事务与原子 JSON 快照写入，支持只读目录挂载下自动回退临时运行目录。

## 2. 子系统职责与模块边界

各功能子系统采用物理子包隔离，仅通过公开契约（`contracts.py` / `service.py` / `__init__.py`）交互，模块依赖保持严格有向无环图（DAG）。

| 子系统 | 核心职责 | 调用入口 | 关键源码 | 对应测试 |
| --- | --- | --- | --- | --- |
| 地形特征批不变组装 | 固定量纲归一化、Padding 掩码传播以及海拔/非雪季/非有限遥测 OOD 拒识 | 模块门面 `service.py` | `src/ski_resort_rank/slope_feature_mixer/contracts.py`, `src/ski_resort_rank/slope_feature_mixer/feature_assembler.py`, `src/ski_resort_rank/slope_feature_mixer/service.py` | `tests/test_slope_feature_mixer.py` |
| 雪票意图精排校准 | 批不变雪票/等级精排打分、IPS 倾向加权、最大偏移稳定 Softmax 与自由能 OOD 拒识 | 模块门面 `service.py` | `src/ski_resort_rank/pass_intent_ranker/contracts.py`, `src/ski_resort_rank/pass_intent_ranker/intent_scorer.py`, `src/ski_resort_rank/pass_intent_ranker/service.py` | `tests/test_pass_intent_ranker.py` |
| 融雪衰减与夜场时效 | 下溢钳位高温融雪指数衰减、夜场临闭迫近提权与缆车封道联动 | 模块门面 `service.py` | `src/ski_resort_rank/snowpack_decay_eval/contracts.py`, `src/ski_resort_rank/snowpack_decay_eval/decay_model.py`, `src/ski_resort_rank/snowpack_decay_eval/service.py` | `tests/test_snowpack_decay_eval.py` |
| 雪道难度配额多样重排 | 分位数尺度无关校准融合、最大余额难度配额分配与连续同级/同区滑窗打散 | 模块门面 `service.py` | `src/ski_resort_rank/piste_tier_diversify/contracts.py`, `src/ski_resort_rank/piste_tier_diversify/quota_reranker.py`, `src/ski_resort_rank/piste_tier_diversify/service.py` | `tests/test_piste_tier_diversify.py` |
| 缆车承载与安全围栏 | SQLite WAL 乐观锁维护雪道封锁/大风/夜场/排队规则，按静态严重度确定性裁决 | 模块门面 `service.py` | `src/ski_resort_rank/lift_capacity_fence/contracts.py`, `src/ski_resort_rank/lift_capacity_fence/capacity_guard.py`, `src/ski_resort_rank/lift_capacity_fence/service.py` | `tests/test_lift_capacity_fence.py` |
| 雪场配额版本台账 | SQLite WAL 乐观锁管理难度比例与融雪超参，提供 Hamilton 最大余额整除守恒分配 | 模块门面 `service.py` | `src/ski_resort_rank/resort_slot_ledger/contracts.py`, `src/ski_resort_rank/resort_slot_ledger/quota_store.py`, `src/ski_resort_rank/resort_slot_ledger/service.py` | `tests/test_resort_slot_ledger.py` |
| 终排决策审计与回放 | 排序单与拒绝清单 WAL 落盘、空正例安全指标与香农熵核验、原子导出与回放校验 | 模块门面 `service.py` | `src/ski_resort_rank/ski_decision_audit/contracts.py`, `src/ski_resort_rank/ski_decision_audit/audit_journal.py`, `src/ski_resort_rank/ski_decision_audit/service.py` | `tests/test_ski_decision_audit.py` |

## 3. 边界条件与可靠性设计

下表汇总系统在数值计算、时间窗口、并发版本、数据隔离及状态同步等关键边界上的工程保护策略：

| 边界场景 | 异常风险与背景 | 工程实现方案 | 代码位置 | 验证测试 |
| --- | --- | --- | --- | --- |
| 规则优先级冲突仲裁 (M5) | 同一雪场同时触发雪崩封道、大风停运与排队拥堵时，按规则录入顺序覆盖导致安全拦截漏判 | 维护静态优先级映射 `LIFT_RULE_SEVERITY`，按 `(-severity, rule_type, reason_code)` 排序裁决 | `src/ski_resort_rank/lift_capacity_fence/capacity_guard.py:12`, `src/ski_resort_rank/lift_capacity_fence/capacity_guard.py:22` | `tests/test_lift_capacity_fence.py::TestLiftCapacityFence::test_avalanche_wind_queue_precedence_order_invariant` |
| 离散配额舍入守恒分配 (M6 / M4) | 各难度配额按比例四舍五入后总名额少于或多于 `top_k`，导致展示名额不守恒 | 采用 Hamilton 最大余额法 `allocate_largest_remainder_quotas`，确保 `sum(quotas) == total_slots` | `src/ski_resort_rank/resort_slot_ledger/quota_store.py:13`, `src/ski_resort_rank/piste_tier_diversify/quota_reranker.py:33` | `tests/test_resort_slot_ledger.py::TestResortSlotLedger::test_largest_remainder_exact_conservation_for_all_k`, `tests/test_piste_tier_diversify.py::TestPisteTierDiversify::test_largest_remainder_tier_quota_conservation` |
| 并发更新乐观锁冲突拦截 (M5 / M6) | 并发提交雪道配额或缆车停运变更时，陈旧请求覆盖新生效版本 | 在 `BEGIN IMMEDIATE` 事务内比对 `expected_version`，冲突抛出 `QuotaVersionConflict`（HTTP 409 / CLI 2） | `src/ski_resort_rank/lift_capacity_fence/capacity_guard.py:174`, `src/ski_resort_rank/resort_slot_ledger/quota_store.py:133` | `tests/test_lift_capacity_fence.py::TestLiftCapacityFence::test_optimistic_lock_rejects_stale_lift_update`, `tests/test_resort_slot_ledger.py::TestResortSlotLedger::test_optimistic_lock_rejects_stale_quota_publish` |
| 极端得分数值溢出稳定性 (M2 / M3) | 精排 Logits 达 `±500` 时直接 `exp` 上溢，或极长高温融雪时长下指数下溢归零引发除零塌陷 | `logsumexp_stable` 减去局部最大值；`clamped_exp` 将指数参数钳位至 `[-60.0, 20.0]` | `src/ski_resort_rank/pass_intent_ranker/intent_scorer.py:13`, `src/ski_resort_rank/snowpack_decay_eval/decay_model.py:15` | `tests/test_pass_intent_ranker.py::TestPassIntentRanker::test_extreme_logits_logsumexp_and_softmax_no_nan`, `tests/test_snowpack_decay_eval.py::TestSnowpackDecayEval::test_extreme_melt_duration_underflow_clamped` |
| 空集与零正样本安全评测 (M1 / M3 / M4 / M7) | 空候选集、全员 OOD/封场或无正例标注时计算 NDCG/熵触发 `ZeroDivisionError` | 显式区分 `EMPTY_RESORT_INPUT`、`EMPTY_FINE_CANDIDATES`、`NO_ELIGIBLE_RESORTS`、`NO_POSITIVE_RELEVANCE` | `src/ski_resort_rank/snowpack_decay_eval/decay_model.py:63`, `src/ski_resort_rank/ski_decision_audit/audit_journal.py:15` | `tests/test_slope_feature_mixer.py::TestSlopeFeatureMixer::test_empty_resort_input_returns_explicit_status`, `tests/test_ski_decision_audit.py::TestSkiDecisionAudit::test_empty_relevance_returns_safe_none_ndcg_without_zero_division` |
| 置信度校准与分布外拒识 (M1 / M2) | 仅剩 1 条低海拔夏季异常雪场时 Softmax 仍输出概率 `1.0` 造成高置信误放行 | 在特征阶段拦截非雪季/超海拔/非有限 OOD；在精排阶段联合 `max_logit` 与自由能执行 `REJECT_OOD_LOW_EVIDENCE` | `src/ski_resort_rank/slope_feature_mixer/feature_assembler.py:12`, `src/ski_resort_rank/pass_intent_ranker/intent_scorer.py:86` | `tests/test_slope_feature_mixer.py::TestSlopeFeatureMixer::test_off_season_month_rejected_as_ood`, `tests/test_pass_intent_ranker.py::TestPassIntentRanker::test_single_weak_candidate_rejected_by_free_energy_gate` |
| 多路异构分数融合与位置纠偏 (M2 / M4) | 意图分与雪况分直接相加易被 `1000x` 量纲放大吞没，且高曝光雪场挤压尾部优质雪场 | 采用 `rank_quantile_map` 分位数映射保持 `1000x` 缩放不变性，并结合裁剪 IPS 逆倾向加权纠偏 | `src/ski_resort_rank/pass_intent_ranker/intent_scorer.py:45`, `src/ski_resort_rank/piste_tier_diversify/quota_reranker.py:11` | `tests/test_pass_intent_ranker.py::TestPassIntentRanker::test_ips_propensity_weight_increases_for_deeper_slots`, `tests/test_piste_tier_diversify.py::TestPisteTierDiversify::test_quantile_calibration_invariant_to_1000x_scaling` |
| 夜场紧迫与缆车拥堵融合 (M4) | 终排仅融合意图与雪质，夜场紧迫 `night_urgency_boost` 与拥堵 `capacity_penalty` 被静默丢弃；重罚拥堵会压低高粉雪好场，温和折减又怕夜场紧迫盖过排队代价 | 终排融合两项有界贡献 `rerank_score = base + night_urgency_contribution - congestion_contribution`，均按固定物理锚点归一，避免依赖候选集极值的尺度失真；夜场越近闭场贡献越高，同等雪质下名次靠前 | `src/ski_resort_rank/piste_tier_diversify/quota_reranker.py:11`, `src/ski_resort_rank/snowpack_decay_eval/decay_model.py` | `tests/test_piste_tier_diversify.py::TestPisteTierDiversify::test_night_urgency_fused_rank_near_close_beats_far_at_equal_snow`, `tests/test_piste_tier_diversify.py::TestPisteTierDiversify::test_fused_contributions_invariant_to_1000x_intent_scaling` |
| 拥堵硬约束 (M4) | 开放不足 1/4 或排队超 30 分钟的雪场可能凭意图分挤到同等雪质顺畅雪场之前 | 排序阶段对同等雪质（分位数相等）的拥堵雪场施加支配性约束，确保顺畅雪场先行；同时施加拥堵折扣 | `src/ski_resort_rank/piste_tier_diversify/quota_reranker.py:84` | `tests/test_piste_tier_diversify.py::TestPisteTierDiversify::test_congested_resort_never_precedes_equal_quality_flowing_resort` |
| 逐雪场贡献对账与发布闸门 (M7) | 紧迫提权与拥堵折减融合后若尺度失真，名次错位且审计无法定位 | 审计按雪场逐条核验 `base + night - congestion == rerank_score`，对不上抛出 `ContributionReconciliationError` 拒绝发布（HTTP 409），WAL 落盘前后均复核并记录 `contribution_ok` / 失配雪场 | `src/ski_resort_rank/ski_decision_audit/audit_journal.py`, `src/ski_resort_rank/core/resort_db.py` | `tests/test_ski_decision_audit.py::TestSkiDecisionAudit::test_unreconciled_contribution_blocks_publication`, `tests/test_ski_decision_audit.py::TestSkiDecisionAudit::test_fused_slate_contributions_reconcile_and_persist` |
| 单条与拼批推理结果一致性 (M1 / M2 / M3) | 动态拼批与 Padding 掩码引入批内极值/均值统计量，导致单条与批量推理分数不一致 | 全程采用固定物理量纲归一化与逐样本独立打分，彻底隔离掩码槽位，保证 `batch=1` 与 `batch=8` 误差 `<1e-9` | `src/ski_resort_rank/slope_feature_mixer/feature_assembler.py:53`, `src/ski_resort_rank/pass_intent_ranker/intent_scorer.py:56` | `tests/test_slope_feature_mixer.py::TestSlopeFeatureMixer::test_batch_invariance_under_padding_masks`, `tests/test_pass_intent_ranker.py::TestPassIntentRanker::test_batch_invariance_single_vs_padded_batch`, `tests/test_snowpack_decay_eval.py::TestSnowpackDecayEval::test_batch_invariance_decay_score_single_vs_batch` |

## 4. 核心不变式与一致性约束

- **版本与缓存一致性**：每次策略、词典、特征契约或权限配置发生发布或回滚，均生成确定性配置指纹并同步失效关联子系统缓存。
- **并发写原子性**：所有状态切换均在 SQLite WAL 事务内执行版本校验与原子落盘，过期提交直接拒绝并保留错误码。
- **数值与边界稳定性**：概率归一化、方差归约与空集指标计算均经过极端值保护，确保无 `NaN` / `Inf` 或除零异常。

## 5. 运行边界与非目标范围

- 本系统定位为单机离线自足的检索/推荐核心引擎（CLI + 标准库 HTTP 服务），不依赖外部消息队列、分布式向量库或第三方 Python 运行时包。
- 持久化状态默认写入本地 SQLite WAL 数据库与原子 JSON 快照文件；容器部署支持纯标准库跨架构（`arm64` / `amd64`）无网运行。
