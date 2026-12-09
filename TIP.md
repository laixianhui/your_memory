# Steelhead 实施备忘（TIP）

- 创建时间：2026-12-08
- 适用范围：Milestone 0 存储内核实现期间
- 原则：先记录，集中修正；实现以本文件为准，文档随后同步。

这份文件只记录“小改动”，不改变单实例、事件溯源、版本链和分级遗忘的总体设计。

## 1. 统一拒绝状态与 status 唯一判定源

- `docs/02-technical-implementation.md` §7.3、§7.4 中“新版本变为 `rejected` 或 `deleted`”统一写死为 **`rejected`**。
- `rejected` 只表示审批拒绝；`deleted` 只表示用户通过 `memory.forget` 明确遗忘。两者不能混用。
- 状态表、状态机、实现必须一致：
  - `memory.review approve`：目标 `pending -> active`，父版本 `active -> superseded`；
  - `memory.review reject`：目标 `pending -> rejected`，父版本保持 `active`。
- `memory_items.pending_review` 与 `status='pending'` 实质重叠。
  - Milestone 0 实现选择：**`status` 是唯一判定源**，不创建、不读取 `pending_review` 列。
  - 待同步文档：
    - §6.3 删除 `pending_review` 列；
    - §10.3 的 `pending_review = 0` 改为 `status = 'active'`；
    - §7.2–§7.4 删除 `pending_review=1/0` 措辞。

## 2. rebuild 必须兼容已 purge 的事件

- `memory.purge` 会把链内原始事件的 `payload_json` 置空，并写入 `purged_json`。
- 原地 rebuild 重放时，遇到 `payload_json IS NULL` 且 `purged_json` 存在的行：
  1. 跳过 Pydantic 正文校验；
  2. 直接物化为 `status='purged'`、`text=NULL`、`gist_text=NULL`；
  3. 用事件信封的 `recorded_at` 计算 `recorded_ms`；
  4. `sort_ms = recorded_ms`；
  5. 不写 FTS。
- `purged_json` 至少保存：`purged=true`、`root_id`、`item_id`、`scope`、`category`、`kind`、`supersedes_id`。
- rebuild 完成后必须校验：内容事件数 = `memory_items` 行数（含 purged 占位），且 purged 行没有正文和 FTS 残留。

## 3. memory.restore 与 memory.gistify 保持整链对称

- §7.5 已明确 `memory.gistify` 默认作用于整条 `version_root_id`。
- §7.6 实现同样默认整链恢复：`steelhead restore <id>` 解析根版本后恢复链内所有未 purge 版本。
- 不提供“只恢复一个版本”的默认行为，避免同链内不同版本分辨率错位。
- 如果以后需要单版本操作，必须使用显式参数（例如 `--version-only`），并在文档中说明副作用。

## 4. 同一 core 链只允许一个 pending 候选

- 人格卡已有待审 v2 时，维护任务再次生成 v3：
  - 应用层在写入新候选前，将同 `version_root_id` 下旧的 `pending` 行标记为 `rejected`；
  - 新候选成为唯一 pending；
  - 不允许审批队列出现多个同链候选。
- 该规则同时适用于 `memory.create`、`memory.update`、`memory.reflect` 产生的 core 候选。
- 自动拒绝旧草稿时，在事件 payload 中记录 `auto_rejected_pending_ids`，便于审计。

## 5. 文档与图表的零星笔误

- `docs/01-design.md` §8：“写 `core` 必须带 `user_confirmed=true`，并经过 review 延迟”改为“并经过人工审批；`core_review_delay_hours` 只用于提醒”。
- `docs/01-design.md` §13.23：“work 写 core 受组合、确认和 review 延迟限制”改为“受组合、确认和人工审批限制”。
- `docs/02-technical-implementation.md` §16.2：“work 写 core 的组合限制和 review 延迟”改为“组合限制和人工审批”。
- `docs/steelhead.md` 图 4 的 `Active -->|"core update"| Pending` 表示“派生出一条新的 pending 候选，原 active 保持不变”，可在图注中补一句，避免误读为原版本失效。

## 6. Milestone 0 实现约定

- `memory.purge` 只允许清理已经 `deleted` 的版本链；CLI 提示先执行 `steelhead forget`。
- `memory.review` 只允许审批 `pending` 行；其他状态返回 `INVALID_STATE`。
- `memory.update` 使用 `expected_version` 与 `updated_event_seq` 比较，不一致返回 `STALE_WRITE`。
- `sort_ms = COALESCE(occurred_ms, recorded_ms)`；低精度时间只保留区间，不猜测具体时刻。
- 所有时间比较只使用 UTC 毫秒列；RFC3339 字符串只用于展示与审计。
- 数据库迁移只使用幂等 SQL（`CREATE TABLE IF NOT EXISTS`），版本号写入 `meta.schema_version` 与 `PRAGMA user_version`。
- 本阶段不实现 MCP 网络层；MCP 工具在 Milestone 1 接入同一 `Store` API。

## 7. 待办

- [x] 同步 §1 的文档措辞与 schema；
- [x] 同步 §5 的三处文字与图注；
- [x] Milestone 1 接入 MCP 时复核 core 审批队列；
- [x] 引入向量层前复核“时间不进入向量”的约束。
