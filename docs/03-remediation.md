# Steelhead 设计整改文档

- 状态：Draft v0.1
- 关联文档：`docs/01-design.md`（下称 01）、`docs/02-technical-implementation.md`（下称 02）
- 目的：修正评审发现的矛盾、缺口和不一致，给出确定的处理决定，作为修订 01/02 的依据

## 0. 使用方式

每个整改项包含：

- **问题**：现状和后果；
- **决定**：采用的方案，必要时注明放弃的方案；
- **修改位置**：需要改动的 01/02 章节；
- **验收**：可执行的测试或检查。

整改项编号：`R` 为正确性和缺口问题，`C` 为文档一致性问题。

### 0.1 优先级与里程碑

| 优先级 | 整改项 | 完成时点 |
|---|---|---|
| P0 | R1、R2（设计）、R3、R5、R6、R7、C5、C6 | Milestone 0 开工前 |
| P1 | R4、R8、R11、R12、R13、R14、R15、R16、C1、C2、C4 | Milestone 1 内 |
| P2 | R2（实现）、R9 | Milestone 2 内 |
| P3 | R17、C3 | Milestone 3 内 |
| P4 | R10 | Milestone 4 内 |

P0 项会改变事件 schema 或状态机，必须在写第一行存储代码前定稿，否则后续需要迁移已有事件。

### 0.2 新增和变更的事件类型

| 事件类型 | 变更 | 来源整改项 |
|---|---|---|
| `memory.resolve` | 新增：合并并发冲突，可替代多个父版本 | R6 |
| `memory.reinforce` | 新增：会话结束时记录被使用的记忆，替代本机召回统计 | R9 |
| `memory.restore` | 新增：用户恢复梗概化记忆的原文分辨率 | R4 |
| `memory.purge_request` | 新增：发起物理清理，列出受影响事件 | R2 |
| `memory.purge_ack` | 新增：设备确认已清除目标正文 | R2 |
| `device.register` / `device.retire` | 新增：设备注册与退役 | R2、C6 |
| `memory.forget` | 变更：默认作用于整条版本链并级联派生记忆 | R3 |
| `memory.gistify` | 变更：`gist_text` 写入 payload，原文移出 MCP 可达范围 | R4、R10 |

## 1. 正确性问题

### R1 personality 的 scope 校验

**问题**：02 §5.2 示例为 `scope=chat` + `category=personality`，违反 02 §5.4"personality 必须位于 core"。02 §7.2 写"强制写入 scope=core"，即服务端静默改写调用方参数，调用方无法发现错误。

**决定**：

1. 服务端只校验，不改写。非法组合返回错误 `INVALID_SCOPE_FOR_CATEGORY`，不写事件。
2. 事件重放时遇到非法组合（例如旧版本写入或手工篡改），整行移入 `quarantine/`，由 `doctor` 报告。
3. 新增 scope × category 合法矩阵，作为唯一规则来源：

| category | core | chat | work | diary |
|---|:---:|:---:|:---:|:---:|
| `personality` | ✓ | | | |
| `relationship` | | ✓ | | |
| `episodic` | | ✓ | ✓ | |
| `skill` | ✓ | ✓ | ✓ | |
| `expert` | | ✓ | ✓ | |
| `project` | | | ✓ | ✓（仅 `kind=diary`） |

`core` 下的 `skill` 只用于跨模式通用的工作方法偏好，写入规则见 R14。

**修改位置**：02 §5.2 示例改为 `scope=core`；02 §5.4 约束替换为上表；02 §7.2 "强制写入 scope=core" 改为"校验失败即拒绝"；01 §2.4、§4 引用该矩阵。

**验收**：

- `memory_remember(scope=chat, category=personality)` 返回 `INVALID_SCOPE_FOR_CATEGORY`，事件目录无新增行；
- 手工构造非法事件行，`index rebuild` 后该行进入 `quarantine/`，`doctor` 报告 1 条。

### R2 物理清理（purge）

**问题**：

- 02 §5.3 规定事件不可修改，02 §8.7 又要求从所有副本移除原事件；
- 移除别的设备文件中的行，违反 02 §8.1"不得写别的设备的文件"；
- "所有设备同步完成"无法判断，没有设备注册表和确认机制；
- Git 历史、Syncthing 文件版本、`backups/` 都保留原文；
- 清理后重建，指向已删除事件的 tombstone 会永久 pending。

**决定**：purge 由每台设备清除自己写过的事件正文，改写为"脱敏存根"，再写确认事件。V1 只实现设计和存根格式（P0），执行流程放到 Milestone 2（P2）。

放弃的方案：crypto-shredding（按记忆加密正文、销毁密钥）。密钥本身需要跨设备同步，销毁密钥同样要改写共享文件，复杂度没有降低。

#### R2.1 设备注册表

- 新设备首次启动写入 `device.register`（`device_id`、显示名、注册时间）；
- 停用设备写入 `device.retire`，之后其文件只读，不再参与确认；
- "所有设备" = 已注册且未退役的设备集合，由事件日志派生，可重建。

#### R2.2 事件不可变原则的修订

02 §5.3 改为：

> 事件的**结构字段**（`event_id`、`device_id`、`device_seq`、`hlc`、`event_type`、`scope`、`category`、`kind`、`target_id`）写入后不可修改。唯一允许的改写是 purge：由事件的原写入设备把 `payload` 替换为存根。

存根格式：

```json
{
  "schema_version": 1,
  "event_id": "0190...",
  "device_id": "windows-desktop",
  "device_seq": 17,
  "hlc": "...",
  "event_type": "memory.create",
  "scope": "chat",
  "category": "episodic",
  "kind": "event",
  "payload": null,
  "purged": {
    "by_event_id": "<memory.forget 的 event_id>",
    "payload_sha256": "<原 payload 的哈希>"
  }
}
```

存根保留结构字段，因此依赖关系、`device_seq` 连续性和 tombstone 目标都仍然成立，重建不会出现 pending。

#### R2.3 执行流程

```text
用户执行 steelhead purge <forget_event_id>，显式确认不可逆
  -> 本机写 memory.purge_request（列出受影响的 event_id）
每台设备同步到 purge_request 后：
  -> 改写自己文件中受影响的行为存根（写临时文件 + 原子替换）
  -> 清除本机 index、quarantine、logs、backups 中的对应正文
  -> 写 memory.purge_ack(device_id, forget_event_id)
所有注册设备的 ack 到齐：
  -> 状态变为 purged
```

- 原子替换后，`event_files` 游标按 02 §6.6 检测到文件被替换，从偏移 0 重扫；
- 仍未 ack 的设备，`doctor` 报告"purge 待完成"及设备名。

#### R2.4 外部副本

文档必须明确说明这些位置不在 Steelhead 控制范围内：

- Git 同步：历史中仍有原文，必须由用户执行历史改写（`git filter-repo`）并强推，Steelhead 只给出提示，不自动执行；
- Syncthing：需关闭 File Versioning 或手动清理 `.stversions/`；
- 用户自行制作的离线备份。

`steelhead purge` 结束时打印上述检查清单。01 §7.4.2 的承诺改为"Steelhead 管理的所有副本中清除正文"，并列出例外。

**修改位置**：01 §7.4.2、§10；02 §5.1、§5.3、§7.6、§8.7、§15.4、§15.5。

**验收**：

- 两设备场景：A 写入记忆，B 执行 forget + purge，A 同步后两边事件文件中都不含原文，`grep` 原文无结果；
- purge 后执行 `index rebuild`，无 pending 事件，`doctor` 无"缺失目标"；
- 一台设备离线时 `doctor` 报告 purge 待完成。

### R3 明确遗忘的级联范围

**问题**：01 §7.4.2 要求从摘要和反思中移除，02 §7.6 只处理目标行。遗忘 v2 后，v1 仍可通过 `memory_history` 读到；反思、会话摘要、`profile.md` 可能残留原文。

**决定**：

1. **默认作用于整条版本链**。`memory.forget` 的 payload 增加 `granularity`：
   - `chain`（默认）：`version_root_id` 下所有版本变为 `deleted`；
   - `version`：只删除指定版本，用于"那条纠正记错了"这类场景，需要调用方显式传入。
2. **派生记忆级联**。所有派生产物必须登记来源：
   - `memory.reflect`、会话摘要、合并生成的记忆、`gist_text` 都在 payload 中写 `derived_from: [item_id...]`；
   - 新增派生关系表 `memory_derivations(derived_id, source_id)`，重放时生成。
3. 应用 `memory.forget` 时：
   - 查出所有 `derived_from` 含被删 ID 的派生记忆，状态标记为 `stale`（新增状态），从默认召回中排除；
   - 把这些派生记忆加入整合任务的重新生成队列，重新生成时排除已删除来源；
   - 无法重新生成（来源全部被删）的派生记忆一并 `deleted`。
4. `profile.md` 和人格卡是派生产物，forget 后立即触发重新生成。
5. 无法追踪来源的派生内容不允许写入。`derived_from` 为必填字段，缺失时拒绝写入。

`status` 取值增加 `stale`，含义：来源发生变化，等待重新生成，默认不召回。

**修改位置**：01 §7.4.2；02 §5.2（新增 `derived_from`、`granularity`）、§6（新增 `memory_derivations` 表）、§6.3 `status`、§7.6、§7.7。

**验收**：

- 创建 v1，update 为 v2，forget v2：`memory_history` 不返回 v1 正文；
- 基于记忆 A、B 生成反思 R，forget A：R 变为 `stale`，默认召回不返回 R；重新生成的反思中不含 A 的 canary 字符串；
- forget 后 `profile.md` 中不含被删记忆的 canary 字符串。

### R4 梗概化与"功能性真遗忘"的表述

**问题**：01 §7.4.1 声称梗概化后模型"确实想不起细节"。但 02 §7.4 保留原文且历史查询可读，02 §6.4 的 FTS 同时索引原文，模型调用一次 `recall` 就能拿回细节。这就是 01 §7.4.3 禁止的假遗忘。

**决定**：

1. 梗概化后，原文移出所有 MCP 可达路径：
   - FTS 只索引 `gist_text`，不再索引 `text`；
   - 所有 MCP 工具（含 `memory_recall`、`memory_history`、`memory_timeline`）对 `fidelity != full` 的记忆只返回 `gist_text`；
   - `include_archived`、历史查询都不能取回原文。
2. 原文只能通过本地 CLI `steelhead show --raw <id>` 由用户本人查看，不经过模型。
3. 用户可以执行 `steelhead restore <id>`，写入 `memory.restore` 管理事件，把 `fidelity` 恢复为 `full`。这是用户主动"提醒"模型，不是模型自己想起来。
4. 01 §7.4.1 的表述改为："模型能访问的只有摘要或梗概；原文作为用户审计数据保留，模型无法取回"。

放弃的方案：保持原文可由模型检索，只修改 01 的措辞。这样"自然遗忘"只剩默认上下文降级，与 01 §7.4 的拟人目标不符。

**修改位置**：01 §7.4.1、§7.4.3 状态表；02 §6.4、§7.4、§9.2、§9.3、§10.5。

**验收**：

- 对含 canary 字符串的记忆执行 gistify（gist 中不含 canary），之后任何 MCP 工具、任何参数组合的返回中都不含 canary；
- FTS 搜索 canary 字符串无结果；
- `steelhead show --raw` 能显示原文。

### R5 增量合并与全量重建的一致性

**问题**：02 §7.1 用 `last_applied_hlc` 作游标，02 §8.5 按 HLC 排序应用。离线设备晚到的事件 HLC 更小：用游标过滤会漏掉；不过滤则按到达顺序应用，同一记忆的 update/archive/forget 最终状态可能与按 HLC 全量重建不同，02 §15.3"重建后一致"不成立。

**决定**：采用"按版本链局部重放"。

1. 删除 `meta.last_applied_hlc` 作为游标的用途。已应用判定只看 `events.event_id` 是否存在，读取位置只看 `event_files.byte_offset`。
2. 每条事件派生一个**链键**：`memory.create` 的链键是自己的 `event_id`；其他事件的链键是目标记忆的 `version_root_id`；`memory.resolve` 涉及多个父版本时取它们共同的 `version_root_id`。
3. 增量应用时，对每条新事件：
   - 如果它的 HLC 大于该链已应用事件的最大 HLC：直接应用；
   - 否则：删除该链在 `memory_items`、`memory_fts`、`memory_derivations` 中的所有行，然后按 HLC 顺序重放该链的全部事件（从 `events` 表读取）。
4. 状态派生必须是"给定链内事件集合，按 HLC 排序后折叠"的纯函数，不依赖应用时刻。全量重建和增量应用共用同一个折叠函数。
5. 跨链影响（R3 的派生级联）在链重放后，对受影响的派生记忆再执行一次标记。

链通常只有几条到几十条事件，局部重放成本可以忽略。

**修改位置**：02 §6.1、§7.1、§8.5、§15.3。

**验收**（性质测试）：

- 随机生成一组事件（含 create/update/archive/forget/resolve），随机打乱到达顺序、分多批增量应用，最终 `memory_items` 与按 HLC 全量重建的结果逐行相等；
- 用例至少覆盖：forget 先于 create 到达、两个并发 update 先后到达、archive 晚于 update 到达。

### R6 并发修改的状态机

**问题**：

- 02 §7.3 把旧行改为 `superseded`，第二个并发 update 指向的已是 superseded 行，处理方式未定义；
- 02 §8.6 把两个版本标为 `conflicted`，但 02 §10.3 `current` 只取 `active`，两者都查不到，与"返回最新 HLC 版本"矛盾；
- 用户合并出的新版本要替代两个父版本，`supersedes_id` 是单值。

**决定**：

1. **冲突判定**：同一链中，存在两个以上 `memory.update` 的 `target_id` 相同，即为分叉。由折叠函数在链内确定性判定，与到达顺序无关（依赖 R5）。
2. **分叉后的状态**：
   - 被共同指向的旧版本：`superseded`；
   - 所有分叉头（没有被任何后续事件替代的版本）：`status=active`，`conflict=1`（新增列，不再使用 `conflicted` 状态）；
   - HLC 最大的分叉头 `is_preferred=1`（新增列）。
3. **查询行为**：
   - `current` 和启动包只返回 `is_preferred=1` 的分叉头，附带 `conflict=true` 和其他分叉头的 ID；
   - `memory_history` 返回所有分叉。
4. **合并**：新增事件 `memory.resolve`，payload 中 `target_ids: [id...]`（数组）。应用后所有被列出的分叉头变为 `superseded`，新版本 `conflict=0`。
5. **对已 superseded 版本的 update**：视为分叉，按第 1 条处理，不拒绝写入。离线设备只能看到旧状态，拒绝写入会丢数据。
6. 从 02 §6.3 `status` 取值中删除 `conflicted`。

普通 update 用 `target_id` 指向单个旧版本，`memory.resolve` 用 `target_ids` 指向多个分叉头（字段规范见 C5）。

**修改位置**：02 §5.1、§5.2、§6.3（新增 `conflict`、`is_preferred` 列，删除 `conflicted`）、§7.3、§7.9、§8.6、§10.3。

**验收**：

- 设备 A、B 离线各自 update 同一 v1，同步后：v1 为 `superseded`，两个分叉头均 `active` 且 `conflict=1`，`current` 返回 HLC 较大者并附带冲突提示；
- 执行 `memory.resolve` 后，`current` 只返回合并版本，`conflict=false`；
- 两台设备的最终状态一致，与同步顺序无关。

### R7 时间字段的存储与比较

**问题**：02 §10.1 规定 `recorded_at` 用 UTC，其他字段保留 `+08:00` 偏移。02 §10.3 直接对 TEXT 做 `valid_to > ?` 和 `ORDER BY COALESCE(occurred_at, recorded_at)`，带不同偏移的字符串按字典序比较，结果与时间顺序不一致。02 §6.3 的索引有同样问题。

**决定**：

1. 事件 payload 中保留原始 RFC3339 字符串（含偏移），用于展示和审计。
2. `memory_items` 为每个时间字段增加排序列，统一存 UTC 毫秒整数：

| 原字段 | 排序列 |
|---|---|
| `occurred_at` | `occurred_ms` |
| `recorded_at` | `recorded_ms` |
| `valid_from` | `valid_from_ms` |
| `valid_to` | `valid_to_ms` |

3. 增加 `sort_ms INTEGER NOT NULL`，应用事件时计算为 `COALESCE(occurred_ms, recorded_ms)`。02 §6.3 的 `ix_items_scope_time` 改为对 `(scope, sort_ms)` 建索引，查询写法与索引列一致，避免表达式索引因写法差异不被命中。
4. 所有 SQL 比较和排序只使用 `*_ms` 列。
5. 低精度时间（`month`、`season`、`year`）的 `occurred_ms` 取区间起点，另存 `occurred_end_ms` 表示区间终点。时间范围查询按区间重叠判断，避免"2026 年"这样的记忆被"12 月"查询漏掉。
6. `time_precision=unknown` 时 `occurred_ms` 为 NULL，`sort_ms` 回落到 `recorded_ms`，返回结果标注"时间未知，按记录时间排序"。

修改后的当前事实查询：

```sql
SELECT *
FROM memory_items
WHERE scope IN (/* profile 可读 scope */)
  AND status = 'active'
  AND (valid_to_ms IS NULL OR valid_to_ms > :now_ms)
ORDER BY sort_ms DESC, hlc DESC;
```

**修改位置**：02 §6.3、§10.1、§10.3。

**验收**：

- 写入 `occurred_at=2026-12-08T01:00:00+08:00` 和 `2026-12-07T20:00:00Z` 两条记忆，排序结果为后者在前（UTC 分别为 12-07 17:00 和 12-07 20:00）；
- precision=year 的 2026 年记忆，能被 2026-12 的时间范围查询命中。

### R8 中文全文检索

**问题**：

- `unicode61` 把连续汉字切成一个 token，`text`、`gist_text` 列对中文检索无效；
- jieba 结果直接传给 `MATCH`，默认为 AND，`cut_for_search` 产生大量重叠词，召回率很低；
- 用户查询中的 `"`、`-`、`:`、`*`、`OR` 等会造成 FTS5 语法错误，也是注入点。

**决定**：

1. FTS 表只索引分词后的列，原文不进 FTS：

```sql
CREATE VIRTUAL TABLE memory_fts USING fts5(
  item_id UNINDEXED,
  terms,        -- jieba 分词后的正文（fidelity=full 时）或 gist（降级后，见 R4）
  tag_terms,    -- 标签分词结果
  tokenize = 'unicode61 remove_diacritics 2'
);
```

2. 查询构造由服务端完成，不接受原始 MATCH 表达式：
   - 查询文本用 `jieba.cut_for_search` 分词，去除停用词和单字符标点；
   - 每个词转义内部双引号后整体加双引号（`"词"`）；
   - 用 `OR` 连接，按 `bm25(memory_fts)` 排序；
   - 词数上限 16 个，超出时保留 IDF 较高的词。
3. 查询全部为单字或分词后为空时，回退到对 `memory_items.text` 的 `LIKE`（参数绑定，转义 `%` 和 `_`），只在已按 scope 和状态过滤的结果集上执行。
4. jieba 加载用户词典 `$STEELHEAD_HOME/dict.txt`，项目名、人名等可由用户补充。词典变更后需要重建 FTS（`steelhead index rebuild --fts-only`）。

**修改位置**：02 §6.4、§11。

**验收**：

- 写入"我最近在学 Rust 编程"，查询"学习 Rust"可召回；
- 查询 `" OR 1 -- *` 不报错，正常返回空或相关结果；
- 查询"累"（单字）回退到 LIKE 并能命中"最近很累"。

### R9 召回统计与整合任务的归属

**问题**：

- 02 §6.3 规定 `recall_count`、`last_recalled_at` 只在本机、不进事件日志，但归档阈值依赖它们；重建后丢失，各设备算出的 `retention_score` 不同；
- 每台设备都可能独立运行每日整合，各自写出 `memory.archive`、`memory.gistify` 和合并事件，同步后出现重复和互相矛盾的管理事件。

**决定**：

1. **召回强化进入事件日志，但按会话聚合**。新增事件 `memory.reinforce`，在 `memory_session_end` 时写一条，payload 为本会话中实际被使用的 `item_id` 列表。不按每次 recall 写事件，避免日志膨胀。
   - "被使用"由客户端在 `memory_session_end(used_ids?)` 中上报；未上报时取本会话 `memory_recall` 返回过的 ID。
   - `recall_count` 和 `last_recalled_at` 由 `memory.reinforce` 派生，可重建，各设备一致。
2. **`retention_score` 的时间基准固定**。`age_days` 以整合任务运行时传入的 `as_of` 时间计算，并写入产生的管理事件 payload。重建时使用事件中的 `as_of`，不使用重建时的当前时间。
3. **整合任务只在一台设备运行**。`config.toml` 中增加：

```toml
[consolidation]
leader_device = "windows-desktop"
schedule = "daily"
```

   - 非 leader 设备不运行自动整合，只能运行用户手动触发的命令；
   - leader 退役（`device.retire`）后，`doctor` 提示重新指定。
4. **管理事件幂等键**。`memory.archive`、`memory.gistify` 增加 `idempotency_key = sha256(event_type + target_id + as_of_date)`。折叠函数遇到同键重复事件只取 HLC 最小的一条，用于兜底 leader 配置错误的情况。

**修改位置**：02 §5.1、§6.3、§10.5、§14；01 §7.2。

**验收**：

- 删除索引后重建，`recall_count` 与重建前相同；
- 两台设备配置相同 leader，只有 leader 产生 archive 事件；人为让两台都运行，同步后每个目标只有一个有效 archive。

## 2. 缺口问题

### R10 依赖 LLM 的处理环节

**问题**：梗概化、会话总结、合并重复、反思、人格卡压缩、`first_message` 意图识别都需要 LLM，文档没有说明由谁执行。服务端是纯本地进程，没有模型。

**决定**：

1. **服务端不内置 LLM 调用**，所有生成内容由客户端模型产出、服务端校验后落盘。理由：不引入 API 密钥管理和外部网络依赖，符合 01 §2.6 小形态。
2. 按环节分配：

| 环节 | 执行方 | 机制 |
|---|---|---|
| 会话总结、open loops | 客户端模型 | `memory_session_end(summary, open_loops, used_ids)` |
| 意图识别（skill/expert 触发） | 服务端规则 | 对 `first_message` 做 FTS 匹配 skill/expert 的 `tags` 和标题，取 bm25 前 N 条；不做语义理解 |
| 梗概化、合并、反思、人格卡压缩 | 客户端模型 | 新增维护工具（见下） |
| 衰减评分、归档判定 | 服务端规则 | 纯计算 |

3. 新增两个维护工具，只在 `maintenance` 模式下暴露（`steelhead-mcp --profile chat --maintenance`）：
   - `maintenance_next_task()`：返回一项待处理任务（类型、目标记忆的正文、约束如"gist 不超过 50 字"）；
   - `maintenance_submit(task_id, result)`：提交生成结果，服务端校验长度、`derived_from`、scope 后写事件。
   维护模式由用户手动发起，或由客户端的定时任务发起。普通会话不暴露这两个工具。
4. 所有生成结果（`gist_text`、反思正文、人格卡）写入事件 payload，重建时直接读取，不重新生成。
5. 维护任务按 profile 隔离：chat 维护会话只能拿到 `core`、`chat` 的任务，work 同理。

如果之后需要服务端自主运行（无人值守），可增加 MCP sampling 或本地模型适配器，作为 V2 选项，不影响事件格式。

**修改位置**：01 §7.2；02 §9.2、§9.5、§10.5、§17 Milestone 4。

**验收**：

- 关闭网络，服务端所有功能可用，维护任务处于等待状态；
- `maintenance_submit` 提交超长 gist 被拒绝；
- 删除索引后重建，`gist_text` 与重建前逐字相同。

### R11 "新会话"的识别与人格优先加载

**问题**：stdio 进程由客户端管理，一个进程可能跨越多个对话，服务端无法识别"新会话"。02 §9.2 的"自动启动或返回错误"两种方案没有选定。人格优先加载实际依赖模型主动调用 `memory_session_start`。

**决定**：

1. **会话由 `session_id` 标识，不由进程标识**。`memory_session_start` 返回 `session_id`，所有读写工具必须携带。
2. **未携带或无效 `session_id` 时自动启动会话**：服务端先执行一次完整的 `memory_session_start`，把启动包放在本次返回结果的 `session_bootstrap` 字段中，再返回原请求的结果。选择自动启动而不是报错，是因为报错依赖模型理解并重试，部分客户端会直接放弃调用。
3. **会话超时**：`session_id` 闲置超过 `session.idle_timeout_minutes`（默认 120）后失效，下一次调用触发自动启动。
4. **客户端侧补强**（推荐，不强制）：
   - 支持 MCP prompts 的客户端，提供 `steelhead_session` prompt，内容为启动包；
   - 支持 MCP resources 的客户端，提供 `steelhead://personality` 资源；
   - 文档给出 Claude Desktop / Claude Code 的系统提示片段："每次新对话开始时先调用 memory_session_start"。
5. 01 §4.2 "必须先加载人格记忆"的保证范围改写为："服务端保证任何一次记忆返回之前，本会话已加载人格记忆"。不承诺"每个新对话"，因为服务端无法观察对话边界。

**修改位置**：01 §4.2、§4.9、§8；02 §9.2、§9.5、§14。

**验收**：

- 不调用 `memory_session_start` 直接调用 `memory_recall`：返回中包含 `session_bootstrap`，且其中 `personality` 在 recall 结果之前；
- 超时后再次调用触发新的启动包。

### R12 按 profile 区分启动包

**问题**：relationship 和大部分 episodic 在 `chat` scope，work profile 读不到。01 §4.9 的加载顺序对两个 profile 相同，work 启动包几乎为空，预算设计失去意义。

**决定**：两个 profile 使用不同的启动包配方。

| 层 | chat profile | work profile | 预算 |
|---|---|---|---:|
| 1 | personality | personality | 600 |
| 2 | relationship 摘要 | 当前活跃项目状态（最近 14 天有更新的 project） | 250 / 400 |
| 3 | 上次 chat 会话摘要 | 上次 work 会话摘要 | 350 |
| 4 | 最近 episodic（chat） | 最近 episodic（work）与开放任务 | 500 |
| 5 | chat 开放事项 | work 开放事项 | 250 |
| 6 | 触发的 skill / expert | 触发的 skill / expert | 400 |
| 7 | 明确提到项目时的 diary | 明确提到的项目详情 | 400 |

- work profile 的 personality 层只加载人格卡中与沟通和工作方式有关的部分（人格卡分段见 R13）；
- 配方写在 `config.toml` 的 `[session.chat]`、`[session.work]` 中，可调整。

**修改位置**：01 §4.9、§4.10；02 §9.5、§14。

**验收**：

- work profile 启动包第 2 层非空（存在活跃项目时），且不含任何 `chat` scope 的 ID；
- chat profile 启动包不含任何 `work` scope 的 ID。

### R13 会话摘要、open loops 和人格卡的归属

**问题**：`memory_session_end` 写入的会话摘要和开放事项没有对应 category 和 scope。人格卡（`personality_card`）的存储方式也不明确：是独立事件还是由多条人格记忆派生。

**决定**：

1. **会话摘要**：`category=episodic`，`kind=reflection`，`tags` 含 `session_summary`，scope 为当前 profile 的私有 scope（chat → `chat`，work → `work`）。"上次会话摘要"按 profile 分别取最近一条。
2. **开放事项**：`category=episodic`，`kind=commitment`，scope 同上。完成后用 `memory.update` 写入 `status_note=done` 的新版本，再由 archive 规则处理。
3. **人格卡**：
   - 单条人格记忆（`kind=preference/fact`）是原始证据，可以有多条；
   - 人格卡是一条 `category=personality`、`kind=reflection`、`canonical_key=personality.card` 的记忆，`derived_from` 列出全部证据 ID；
   - 人格卡按段落分为 `communication`、`values`、`boundaries`、`ai_persona`、`work_style`，每段在 payload 中独立存放，供 R12 按 profile 选取；
   - 启动包只加载人格卡，不加载单条证据；人格卡不存在时加载证据并截断到 600 tokens，同时返回 `personality_card_missing=true` 并生成维护任务。
4. 600 tokens 的上限针对人格卡，不针对证据条数。`maintenance_submit` 提交超限的人格卡时拒绝。
5. token 计数使用固定估算：中文按 1 字 ≈ 1 token，其他按 `len(text) / 4`。不依赖具体模型的 tokenizer，保证各设备计算一致。

**修改位置**：01 §3.4、§4.2、§4.10；02 §5.4、§9.5。

**验收**：

- 写入 3 条人格证据但无人格卡：启动包 personality 层不超过 600 tokens，并返回 `personality_card_missing=true`；
- chat 和 work 的"上次会话摘要"分别来自各自 scope。

### R14 core scope 的写入控制

**问题**：02 §9.1 对两个 profile 写 `core` 只写了"受控"。work profile 若能写入任意 core 内容，chat profile 随后就能读到，隔离失效。

**决定**：

1. 写 `core` 只允许以下组合（与 R1 矩阵一致）：
   - `category=personality`，`kind ∈ {preference, fact}`；
   - `category=skill`，`kind=preference`（通用工作方法偏好）。
2. 写 `core` 的调用必须带 `user_confirmed=true`，并在 `source` 中记录 `confirmation_message_id`。服务端无法验证用户是否真的确认，因此同时：
   - 新写入的 core 记忆在 24 小时内带 `pending_review=1`，不进入启动包；
   - 用户通过 `steelhead review`（CLI）或下次启动包中的"待确认人格变化"列表确认后生效；
   - 用户可在 `config.toml` 中关闭此延迟（`core_review_delay_hours = 0`）。
3. work profile 写 core 时额外过脱敏规则（R17）和长度限制（单条不超过 200 字），防止项目内容借道进入 core。

**修改位置**：01 §2.4；02 §9.1、§9.2。

**验收**：

- work profile 写 `core` + `category=episodic` 被拒绝；
- 未带 `user_confirmed` 写 core 被拒绝；
- 带 canary 的 work 内容即便以 personality 写入 core，在 review 前不出现在 chat 启动包中。

### R15 `canonical_key` 的规范

**问题**：`canonical_key` 由模型自由生成，两台设备对同一偏好可能生成不同的键，冲突检测失效。同键 create 的行为也没有定义。

**决定**：

1. `canonical_key` 采用受控词表：`$STEELHEAD_HOME/keys.toml` 定义允许的前缀和示例，例如 `preference.communication.*`、`fact.location.*`、`personality.card`。词表文件随 `events/` 一起同步。
2. 写入时，服务端在同 scope 内按 FTS 相似度查找已有 active 记忆：
   - 找到 `canonical_key` 相同的 active 记忆：返回 `DUPLICATE_KEY` 及已有记忆 ID，提示调用方改用 `memory_update`；不自动替代；
   - 找到相似度高但键不同的记忆：正常写入，返回 `similar_items` 供模型判断是否应合并。
3. 跨设备同键并发 create 在同步后由折叠函数检测，两条都标为 `conflict=1`，按 R6 的方式处理。
4. 整合任务定期把"相似但键不同"的记忆列为合并候选（维护任务）。

**修改位置**：02 §5.2、§7.2、§10.3、§15.4。

**验收**：

- 同 scope 同键第二次 create 返回 `DUPLICATE_KEY`；
- 两设备离线同键 create，同步后两条均 `conflict=1`。

### R16 V1 的语义检索

**问题**：V1 不启用向量，但 01 §6.3 和 §6.5 的打分公式依赖 `semantic_similarity`，`relationship_proximity` 没有定义。"找和当前情绪相似的事件"无法用 FTS 实现。

**决定**：

1. V1 的 `semantic` 模式更名为 `keyword`，文档如实说明它基于 FTS 关键词匹配。`semantic` 保留给启用向量之后。`mode=auto` 在 V1 路由到 `keyword`。
2. V1 打分公式：

```text
score =
  0.55 * fts_score          # bm25 归一化到 [0,1]，按本次候选集 min-max
+ 0.20 * recency            # exp(-age_days / 30)
+ 0.15 * importance
+ 0.10 * retention_score
```

   删除 `relationship_proximity`。之后若要恢复，需要先定义"关系接近度"的计算方式和数据来源。
3. 01 §6.3 "找和当前情绪相似的事件"移到向量阶段的目标中。V1 的替代方案：写入时由客户端模型填写情绪标签（`tags` 中 `emotion:*` 前缀），按标签检索。
4. 权重写入 `config.toml` 的 `[ranking]`，不硬编码。

**修改位置**：01 §6.3、§6.5、§13；02 §9.4、§12。

**验收**：`mode=semantic` 在未启用向量时返回 `MODE_UNAVAILABLE`；`mode=auto` 返回结果的 `why` 字段注明 `keyword`。

### R17 脱敏规则

**问题**：02 §14 的脱敏规则只匹配 `token`、`password` 等字段名，抓不到真实的密钥值，同时误伤"token 预算"这类正常文本。

**决定**：

1. 规则分两类：
   - **值模式**（命中即替换为 `[REDACTED:<type>]`）：常见密钥前缀（`sk-`、`ghp_`、`xox[bp]-`、`AKIA`）、JWT（三段 base64url）、PEM 块、`key=value` 形式中 value 长度 ≥ 16 且香农熵 > 3.5 的字符串、邮箱、手机号、内网 IP；
   - **结构模式**（整段删除）：代码块、diff 块、绝对文件路径。
2. 字段名匹配仅作为 `key=value` 的上下文判断，不单独触发替换。
3. 规则以内置默认 + `config.toml` 追加的方式配置，允许用户添加客户名称等自定义词表。
4. 脱敏后若正文被删除超过 50%，拒绝发布并提示用户手动整理日记。
5. 脱敏在 `diary_publish` 和 work 写 `core`（R14）时执行。

**修改位置**：02 §13.2、§14。

**验收**：

- `sk-abc...`（真实格式的假密钥）被替换；
- "本次 token 预算是 2500" 不被修改；
- 含代码块的日记发布后不含代码块内容。

## 3. 文档一致性问题

### C1 事件目录布局

01 §10 为 `events/macbook.jsonl`，02 §8.1 为 `events/<device_id>/<YYYY-MM>.jsonl`。

**决定**：以 02 为准。01 §10 示例改为按设备分目录、按月分文件。

### C2 工具名称

01 §8 用 `remember`、`recall` 等短名称，并缺少 `diary_read`、`diary_publish`；02 §9.2 用 `memory_*` 前缀。

**决定**：以 02 为准，统一 `memory_*` 前缀。01 §8 工具列表与 02 §9.2 完全一致，并加入本文新增的 `memory_session_end(summary, open_loops, used_ids?)` 参数和维护模式工具（R10）。01 只保留概念说明，参数细节以 02 为唯一来源。

### C3 开发日记发布流程

02 §9.2 的 `diary_publish(project, date, title, summary, ...)` 接收结构化参数，02 §13.2 描述的是读取日记文件、解析 frontmatter、检查 `visibility`。两套流程并存，按参数调用时 `visibility` 检查无从执行。02 §13.2 的"写入 work profile 的事件日志"也不成立：事件日志按设备划分，不按 profile。

**决定**：

1. 保留两种入口，共用同一条校验管线：
   - MCP 工具 `diary_publish`：结构化参数，`visibility` 由参数提供（默认 `chat`），服务端执行脱敏和白名单；
   - CLI `steelhead diary publish <file>`：读取 frontmatter 后转为同一结构，再进入同一管线。
2. 02 §13.2 最后一步改为"以 work profile 身份写入本机事件文件，事件 `scope=diary`"。

### C4 隔离测试用例

02 §16.4 "work profile 不能调用 diary_read 的私有日记" 与 02 §9.2 "diary_read 只存在于 chat profile" 矛盾。

**决定**：改为两条用例：

- work profile 的工具列表中不存在 `diary_read`；
- chat profile 调用 `diary_read` 不返回 `visibility != chat` 的日记，也不返回任何 `scope=work` 的记忆。

### C5 事件字段位置

02 §5.2 字段说明把 `source` 列为顶层字段，示例放在 `payload` 内。`target_id` 与 `supersedes_id` 在 update 事件中含义重复。

**决定**：

1. `source` 固定在 `payload` 内，字段说明改正。
2. 所有管理事件统一用 `payload.target_id` 指向目标。`memory.update` 中 `supersedes_id` 不再出现在 payload，应用后由 `target_id` 派生到 `memory_items.supersedes_id` 列。
3. `memory.resolve` 使用 `payload.target_ids`（数组），与单目标的 `target_id` 命名保持一致。
4. `version_root_id`、`fidelity`、`conflict`、`is_preferred` 明确标注为"派生字段，不出现在事件中"。

### C6 设备身份与 `device_seq`

02 §15.5 允许"恢复原设备身份"。旧设备仍在运行时，两台机器会以相同的 `device_id` 写入，`(device_id, device_seq)` 冲突，并写同一个事件文件。`device_seq` 的持久化位置未说明。

**决定**：

1. 恢复时默认生成新的 `device_id` 并写 `device.register`；旧设备如确定不再使用，写 `device.retire`。
2. 只有在 `steelhead restore --reuse-device-id` 且用户确认旧设备已停用时，才复用原 ID。复用时 `device_seq` 从该设备已有事件文件中的最大值 + 1 继续。
3. `device_seq` 不单独持久化，启动时从本设备事件文件的最后一条完整行读取。`device.json` 只存 `device_id` 和显示名。
4. 启动检查发现本设备文件中有本进程未写过的、`device_seq` 更大的行（说明有另一台机器在用同一 ID），拒绝写入并报告。

## 4. 修订后的数据结构汇总

### 4.1 `memory_items` 变更

| 变更 | 字段 | 来源 |
|---|---|---|
| 新增 | `occurred_ms`、`occurred_end_ms`、`recorded_ms`、`valid_from_ms`、`valid_to_ms`、`sort_ms` | R7 |
| 新增 | `conflict INTEGER NOT NULL DEFAULT 0`、`is_preferred INTEGER NOT NULL DEFAULT 1` | R6 |
| 新增 | `pending_review INTEGER NOT NULL DEFAULT 0` | R14 |
| 新增 | `chain_max_hlc TEXT`（链内最大 HLC，用于 R5 判定） | R5 |
| 变更 | `status` 取值：删除 `conflicted`，新增 `stale` | R3、R6 |
| 变更 | `recall_count`、`last_recalled_at` 由 `memory.reinforce` 派生 | R9 |

### 4.2 新增表

```sql
CREATE TABLE memory_derivations (
  derived_id TEXT NOT NULL,
  source_id  TEXT NOT NULL,
  PRIMARY KEY (derived_id, source_id)
);
CREATE INDEX ix_derivations_source ON memory_derivations(source_id);

CREATE TABLE devices (
  device_id     TEXT PRIMARY KEY,
  display_name  TEXT,
  registered_hlc TEXT NOT NULL,
  retired_hlc   TEXT
);

CREATE TABLE purge_acks (
  forget_event_id TEXT NOT NULL,
  device_id       TEXT NOT NULL,
  ack_hlc         TEXT NOT NULL,
  PRIMARY KEY (forget_event_id, device_id)
);
```

### 4.3 `meta` 变更

删除 `last_applied_hlc`（R5）。增加 `fts_dict_hash`，用户词典变更时触发 FTS 重建提示（R8）。

### 4.4 状态表（替换 01 §7.4.3 和 02 §6.3）

| 状态 | 含义 | 默认召回 | MCP 历史查询 | 用户 CLI |
|---|---|---|---|---|
| `active` | 当前有效 | 是 | 是 | 是 |
| `superseded` | 已被新版本替代 | 否 | 是 | 是 |
| `archived` | 自然衰减 | 否 | `include_archived=true` 时返回 gist | 是 |
| `stale` | 来源变化，待重新生成 | 否 | 否 | 是 |
| `deleted` | 用户明确遗忘 | 否 | 否 | 仅显示"发生过删除" |
| `purged` | 正文已从受管副本清除 | 否 | 否 | 仅显示"发生过删除" |

`fidelity != full` 的记忆在所有 MCP 路径上只返回 `gist_text`（R4）。

## 5. 新增测试清单

追加到 02 §16：

| 测试 | 类型 | 整改项 |
|---|---|---|
| 乱序增量应用与全量重建结果逐行相等（性质测试） | 单元 | R5 |
| 时区混合排序、低精度区间查询 | 单元 | R7 |
| FTS 特殊字符查询不报错，单字回退 LIKE | 单元 | R8 |
| 值模式脱敏命中 / 正常文本不误伤 | 单元 | R17 |
| gistify 后任何 MCP 返回不含 canary | 集成 | R4 |
| forget 级联：历史版本、反思、`profile.md` 不含 canary | 集成 | R3 |
| 未调用 session_start 时 recall 自动返回启动包 | 集成 | R11 |
| work / chat 启动包 scope 隔离 | 隔离 | R12 |
| work 写 core 的组合限制与 review 延迟 | 隔离 | R14 |
| 并发 update 分叉与 resolve | 多设备 | R6 |
| purge 两设备清除与 ack | 多设备 | R2 |
| 只有 leader 产生整合事件 | 多设备 | R9 |
| 重复 device_id 写入被拒绝 | 多设备 | C6 |

## 6. 待用户决定的事项

以下默认值已在本文中给出，但会影响使用体验，建议确认：

1. **R14 core 写入的 24 小时 review 延迟**：安全但会让"记住我喜欢简短回答"不能当场生效。可选关闭。
2. **R4 原文对模型完全不可达**：梗概化之后，即使用户要求"把细节告诉我"，模型也只能建议用户执行 `steelhead restore`。如果希望模型能在用户明确要求时取回原文，需要回到"只改措辞"的方案，并接受 01 §7.4.1 的拟人承诺变弱。
3. **R10 维护任务由客户端模型执行**：需要用户定期开启维护会话，否则梗概化和人格卡压缩不会发生。若希望无人值守，需要在 V1 引入 API 调用，增加密钥管理和网络依赖。

