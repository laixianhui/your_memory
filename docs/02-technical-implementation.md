# Steelhead 技术落地文档

- 状态：Draft v0.2
- 关联文档：`docs/01-design.md`
- 目标：用一个可靠、可迁移、可离线运行的小型 MCP 服务实现个人记忆框架

## 1. 目标与约束

### 1.1 目标

- 单用户使用；
- 本地优先；
- 通过 MCP 给聊天客户端和工作客户端提供记忆能力；
- 支持多台主机离线写入并最终同步；
- 记忆带有明确的时间语义；
- 数据可检查、可导出、可重建；
- 第一版保持小规模，不引入独立数据库服务。

### 1.2 约束

- 不直接同步 SQLite 文件；
- 不把时间编码成向量；
- 不向模型暴露通用文件系统或 SQL 工具；
- 聊天模式不能访问工作记忆，工作模式不能访问聊天记忆；
- 开发日记只能从工作模式单向投影到聊天模式；
- 单条记忆必须有来源；
- 删除必须能从检索结果中生效。

### 1.3 规模假设

第一版以以下规模设计：

- 10 万条事件以内；
- 1 万条活跃记忆以内；
- 单台设备通常每天写入几十到几百条事件；
- 多设备以低频离线写入为主，不需要实时强一致。

## 2. 技术选型

| 层 | 选型 | 说明 |
|---|---|---|
| 语言 | Python 3.12+ | 生态成熟，适合 MCP 和本地工具 |
| MCP SDK | 官方 `mcp` Python SDK / FastMCP | 先支持 stdio，后续可加 HTTP |
| 数据库 | SQLite 3.40+ | 单文件、FTS5、WAL、易备份 |
| 数据校验 | Pydantic v2 | 事件和工具参数统一校验 |
| 中文分词 | jieba | 用于 FTS5 的中文检索预处理 |
| 打包 | uv | 安装简单，适合本地 MCP 服务 |
| 同步 | Syncthing 或 Git | 只同步事件目录，不同步索引 |
| 测试 | pytest | 单元测试和集成测试 |
| 可选向量 | sqlite-vec + 本地 embedding | 第二阶段再加，不作为 V1 依赖 |

SQLite 使用原生 `sqlite3`，不引入 ORM。记忆系统需要明确的 SQL、事件顺序和事务边界，ORM 在这个规模下没有明显收益。

## 3. 运行时架构

```text
Chat MCP Client ─┐
                 ├──> steelhead-mcp (profile=chat/work)
Work MCP Client ─┘          │
                            ├──> events/*.jsonl
                            ├──> index/memory.sqlite
                            ├──> snapshots/profile.md
                            └──> logs/
```

### 3.1 进程模型

V1 使用 stdio MCP 进程：

- 每个客户端启动一个 `steelhead-mcp`；
- 进程通过本地 SQLite 索引提供查询；
- 写入时先追加事件，再更新索引；
- 同一台机器上 chat 和 work 两个进程可以同时运行，共享同一个 `device_id` 和事件文件；
- 事件文件追加由本机文件锁 `$STEELHEAD_HOME/index/write.lock` 串行化（§8.2）；SQLite 写入依赖 WAL、`busy_timeout` 和短事务。

如果之后需要多个客户端同时高频写入，建议增加一个本地常驻 daemon，由它独占写锁，MCP 进程通过本地 socket 访问。V1 不默认引入 daemon。

### 3.2 读写路径

写入：

```text
MCP tool call
  -> validate
  -> build event
  -> append JSONL (fsync)
  -> apply event to SQLite
  -> return item id
```

读取：

```text
MCP tool call
  -> validate scope and query
  -> query memory_items / memory_fts
  -> optional time filter
  -> rank
  -> return items with provenance
```

索引可以随时从事件日志重建。

## 4. 磁盘布局

运行数据目录由 `STEELHEAD_HOME` 指定，例如：

```text
$STEELHEAD_HOME/
  config.toml
  device.json
  events/
    windows-desktop/
      2026-12.jsonl
    macbook/
      2026-12.jsonl
  index/
    memory.sqlite
    write.lock
  snapshots/
    profile.md
  quarantine/
  backups/
  logs/
```

规则：

- `events/` 是事实来源，需要同步；
- `index/` 是本机缓存和本机锁文件，不同步；锁文件必须放在这里，放进 `events/` 会被同步工具传到其他设备；
- `device.json` 包含本机唯一 `device_id`，不能跨设备复制；
- `snapshots/profile.md` 是派生产物，不同步也可以重建；
- `logs/` 和 `quarantine/` 不同步；
- `backups/` 只备份 `events/` 和配置。

建议目录权限：

- Linux/macOS：`0700`；
- Windows：仅当前用户可读写；
- 云端同步目录必须启用传输加密和磁盘加密。

## 5. 事件模型

### 5.1 事件类型

| 事件类型 | 作用 |
|---|---|
| `memory.create` | 新建一条记忆 |
| `memory.update` | 新建替代版本，标记旧版本失效，并建立版本链 |
| `memory.resolve` | 合并多个并发分叉头，替代多个父版本 |
| `memory.gistify` | 写入 `gist_text`，将原文移出 MCP 可达范围 |
| `memory.restore` | 用户主动恢复梗概化记忆的原文分辨率 |
| `memory.archive` | 将低强度记忆标记为归档，不删除原始事件 |
| `memory.reinforce` | 会话结束时记录实际被使用的记忆 ID，用于派生召回统计 |
| `memory.review` | 用户批准或拒绝一条待确认的 `core` 记忆 |
| `memory.forget` | 用户明确遗忘；默认作用于整条版本链并级联派生记忆 |
| `memory.reflect` | 生成一条反思或会话摘要 |
| `memory.purge_request` | 发起物理清理，列出受影响事件 |
| `memory.purge_ack` | 设备确认已清除目标正文 |
| `device.register` | 设备注册 |
| `device.retire` | 设备退役 |
| `diary.publish` | 发布一条开发日记投影 |

### 5.2 事件信封

每条事件是一行 UTF-8 JSON。`scope` 和 `category` 必须是合法组合；`source` 固定在 `payload` 内；`target_id` / `target_ids` 固定在顶层，以便 purge 存根仍能推出链关系。

```json
{
  "schema_version": 1,
  "event_id": "0190f5f7-9d8a-7d50-9c6b-0b0f0f9a8f10",
  "device_id": "windows-desktop",
  "device_seq": 17,
  "hlc": "2026-12-08T14:22:31.123Z-c0007-windows-desktop",
  "recorded_at": "2026-12-08T14:22:31.123Z",
  "event_type": "memory.create",
  "scope": "core",
  "category": "personality",
  "kind": "preference",
  "target_id": null,
  "payload": {
    "text": "用户偏好简洁、直接的回答",
    "occurred_at": "2026-12-08T00:00:00+08:00",
    "valid_from": "2026-12-08T00:00:00+08:00",
    "valid_to": null,
    "time_precision": "day",
    "time_phrase": "最近",
    "importance": 0.7,
    "confidence": 0.9,
    "sensitivity": "private",
    "tags": ["沟通方式", "偏好"],
    "canonical_key": "preference.communication.length",
    "source": {
      "client": "chat",
      "conversation_id": "conv_001",
      "message_id": "msg_0042"
    }
  }
}
```

字段位置：

- 顶层结构字段：`event_id`、`device_id`、`device_seq`、`hlc`、`recorded_at`、`event_type`、`scope`、`category`、`kind`、`target_id`、`target_ids`、`payload`；
- `target_id`：单目标事件（update、gistify、archive、forget、review、restore）的目标记忆 ID，`memory.create` 和非记忆事件为 `null`；
- `target_ids`：`memory.resolve` 的多个父版本 ID 数组，`memory.reinforce` 的被使用记忆 ID 数组，其他事件省略；
- `payload.source`：来源追踪，不能为空；
- `payload.canonical_key`：受控词表中的事实键，可选；
- `payload.derived_from`：派生记忆的来源，数组元素为 `{id, fidelity}`，`fidelity` 是派生时来源的分辨率，规则见 §7.10；
- `payload.granularity`：`memory.forget` 的 `chain` 或 `version`，默认 `chain`；
- `payload.gists`：`memory.gistify` 为链内每个版本生成的 `{item_id: gist_text}`，规则见 §7.5；
- `payload.decision`：`memory.review` 的 `approve` 或 `reject`；
- `payload.as_of`：管理事件计算保留分数时使用的时间；
- `payload.idempotency_key`：管理事件的幂等键；
- `payload.user_confirmed`：普通写 `core` 时必须为 `true`；
- `payload.confirmation_message_id`：用户确认消息 ID。

以下字段是应用事件后生成的派生字段，不出现在事件中：

- `version_root_id`：聚合整条版本链；
- `fidelity`：`full`、`summary` 或 `gist`；
- `conflict`：是否有并发分叉头；
- `is_preferred`：分叉头中 HLC 最大者；
- `supersedes_id`：由 `target_id` 派生到 `memory_items`。

`scope` 为 `core`、`chat`、`work`、`diary`；`category` 为 `personality`、`relationship`、`episodic`、`skill`、`expert`、`project`；`kind` 为 `event`、`fact`、`preference`、`commitment`、`reflection`、`state`、`diary`。

### 5.3 事件不可变与 purge 例外

事件的结构字段（`event_id`、`device_id`、`device_seq`、`hlc`、`recorded_at`、`event_type`、`scope`、`category`、`kind`、`target_id`、`target_ids`）写入后不可修改。

普通操作只追加事件：

- 修改记忆 = `memory.update`；
- 并发合并 = `memory.resolve`；
- 自然遗忘 = `memory.gistify` 或 `memory.archive`；
- 用户恢复 = `memory.restore`；
- 会话强化 = `memory.reinforce`；
- 人格变化确认 = `memory.review`；
- 明确遗忘 = `memory.forget`；
- 反思摘要 = `memory.reflect`；
- 开发日记 = `diary.publish`。

唯一允许的改写是 purge：把受影响事件的 `payload` 替换为脱敏存根。改写者通常是原写入设备；原写入设备已退役时由 leader 代为改写（见 §8.7）。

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
  "target_id": null,
  "payload": null,
  "purged": {
    "by_event_id": "<memory.forget 的 event_id>",
    "payload_sha256": "<原 payload 的哈希>"
  }
}
```

存根保留全部结构字段，包括 `target_id` / `target_ids`。因此 `chain_key`、依赖关系、`device_seq` 连续性和 tombstone 目标仍然成立，重建不会产生永久 pending。存根事件在折叠时只贡献状态（例如"该版本存在且已删除"），不贡献正文。

### 5.4 `category` 与 scope 合法矩阵

`category` 是必填字段，表达记忆性质和加载策略。`scope` 与 `category` 的组合必须符合下表；非法组合返回 `INVALID_SCOPE_FOR_CATEGORY`，不写事件。

| category | core | chat | work | diary |
|---|:---:|:---:|:---:|:---:|
| `personality` | ✓ |  |  |  |
| `relationship` |  | ✓ |  |  |
| `episodic` |  | ✓ | ✓ |  |
| `skill` | ✓ | ✓ | ✓ |  |
| `expert` |  | ✓ | ✓ |  |
| `project` |  |  | ✓ | ✓（仅 `kind=diary`） |

`core` 写入只允许：

- `category=personality`，`kind ∈ {preference, fact}`；
- `category=skill`，`kind=preference`。

`core` 写入必须带 `user_confirmed=true` 和 `confirmation_message_id`。work profile 写 `core` 还需通过 §13.2 脱敏规则和单条 200 字长度限制。

review 规则（所有 `core` 写入，包括人格卡）：

- 新写入的 `core` 记忆 `pending_review=1`，不进入启动包和 `current` 结果；
- 生效只有一条路径：用户执行 `steelhead review`，写入 `memory.review(target_id, decision=approve)`；拒绝写 `decision=reject`，目标变为 `deleted`（`granularity=version`）；
- 不会因时间到期自动生效。`core_review_delay_hours`（默认 24）只控制提醒：超过该时长仍未处理的待确认项，在下次启动包的 `pending_core_reviews` 中列出，供模型提示用户；
- `core_review_required = false` 时，写入事件本身视为已批准，`pending_review=0`。该配置写入 `config.toml`，重建时按事件中记录的 `payload.review_required` 判断，不按重建时的配置判断；
- `pending_review` 完全由事件派生：存在 approve 事件即为 0，否则为 1。重建结果与时间无关；
- review 状态在第一阶段链内折叠中计算（`memory.review` 与目标同链），并决定版本替代关系：**只有已批准的版本才会替代父版本**。待批准的新版本不影响父版本，被拒绝的新版本变为 `deleted`，父版本保持原状态。规则见 §7.12。

人格记忆规则：

- 单条 `category=personality` 记忆是证据；
- 人格卡是一条 `category=personality`、`kind=reflection`、`canonical_key=personality.card` 的派生记忆；
- 人格卡按 `communication`、`values`、`boundaries`、`ai_persona`、`work_style` 分段，`derived_from` 列出证据 ID；
- 启动包优先加载人格卡；人格卡不存在时加载证据并截断到 600 tokens，返回 `personality_card_missing=true`；
- 人格卡不参与自动 `gistify` 或 `archive`；
- 人格卡只能由 **chat profile** 的维护会话生成，work 维护会话不生成人格卡，避免两个 profile 竞争同一个键；
- 第一张人格卡用 `memory.create`，之后每次重新生成都对当前人格卡执行 `memory.update`，不会触发 `DUPLICATE_KEY`；
- 人格卡与普通 `core` 写入一样进入 review：新版本 `pending_review=1`，用户批准前，启动包继续使用上一版已批准的人格卡；
- 服务端校验人格卡的 `derived_from` 全部指向 `status=active`、`pending_review=0` 的人格证据；内容是否忠于证据由用户 review 把关，服务端不做语义校验。

`category` 不替代 `scope`：`scope` 管访问权限，`category` 管语义和加载策略。

### 5.5 `canonical_key` 规范

`canonical_key` 使用受控词表 `$STEELHEAD_HOME/keys.toml`，例如：

```toml
allowed_prefixes = [
  "preference.communication.*",
  "fact.location.*",
  "personality.card"
]
```

规则：

- 写入时检查前缀是否在词表中；
- 同 scope 内已有相同 `canonical_key` 的 active 记忆时，返回 `DUPLICATE_KEY` 和已有 ID，不自动替代；
- 找到相似度高但键不同的记忆时，正常写入，同时返回 `similar_items`；
- 跨设备同键并发 create 同步后由折叠函数标为 `conflict=1`；
- 整合任务把“相似但键不同”的记忆列为合并候选。

## 6. SQLite 索引结构

以下为逻辑 schema，实际实现通过 migration 管理。

### 6.1 元数据

```sql
CREATE TABLE meta (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);
```

至少保存：

- `schema_version`
- `last_rebuild_at`
- `embedding_model`（启用向量时）
- `fts_dict_hash`（用户词典变更时触发 FTS 重建提示）

`last_applied_hlc` 不再是游标。是否已应用只看 `events.event_id`；读取位置只看 `event_files.byte_offset`。

### 6.2 已应用事件

```sql
CREATE TABLE events (
  event_id TEXT PRIMARY KEY,
  device_id TEXT NOT NULL,
  device_seq INTEGER NOT NULL,
  hlc TEXT NOT NULL,
  recorded_at TEXT NOT NULL,
  event_type TEXT NOT NULL,
  scope TEXT NOT NULL,
  category TEXT NOT NULL,
  kind TEXT NOT NULL,
  target_id TEXT,
  target_ids_json TEXT,
  chain_key TEXT NOT NULL,
  payload_json TEXT NOT NULL,      -- purge 存根存 JSON 字面量 'null'
  purged_json TEXT,                -- 存根的 purged 字段；普通事件为 NULL
  applied_at TEXT NOT NULL
);

CREATE UNIQUE INDEX ux_events_device_seq
  ON events(device_id, device_seq);

CREATE INDEX ix_events_scope_time
  ON events(scope, recorded_at);

CREATE INDEX ix_events_category
  ON events(category, recorded_at);

CREATE INDEX ix_events_chain
  ON events(chain_key, hlc);
```

`events` 表是事件日志的本地应用副本，便于审计和重建。JSONL 仍是事实来源。`chain_key` 由顶层 `target_id` / `target_ids` 派生，不写入事件 JSON，规则见 §7.1。

### 6.3 当前记忆视图

```sql
CREATE TABLE memory_items (
  item_id TEXT PRIMARY KEY,
  version_root_id TEXT NOT NULL,
  scope TEXT NOT NULL,
  category TEXT NOT NULL,
  kind TEXT NOT NULL,
  text TEXT NOT NULL,
  gist_text TEXT,
  occurred_at TEXT,
  occurred_ms INTEGER,
  occurred_end_ms INTEGER,
  recorded_at TEXT NOT NULL,
  recorded_ms INTEGER NOT NULL,
  valid_from TEXT,
  valid_from_ms INTEGER,
  valid_to TEXT,
  valid_to_ms INTEGER,
  sort_ms INTEGER NOT NULL,
  time_precision TEXT NOT NULL DEFAULT 'unknown',
  time_phrase TEXT,
  importance REAL NOT NULL DEFAULT 0.5,
  emotional_salience REAL NOT NULL DEFAULT 0.0,
  pinned INTEGER NOT NULL DEFAULT 0,
  confidence REAL NOT NULL DEFAULT 0.8,
  sensitivity TEXT NOT NULL DEFAULT 'private',
  tags_json TEXT NOT NULL DEFAULT '[]',
  canonical_key TEXT,
  source_json TEXT NOT NULL DEFAULT '{}',
  fold_status TEXT NOT NULL DEFAULT 'active',
  status TEXT NOT NULL DEFAULT 'active',
  fidelity TEXT NOT NULL DEFAULT 'full',
  retention_score REAL NOT NULL DEFAULT 1.0,
  archived_at TEXT,
  last_recalled_at TEXT,
  recall_count INTEGER NOT NULL DEFAULT 0,
  conflict INTEGER NOT NULL DEFAULT 0,
  is_preferred INTEGER NOT NULL DEFAULT 1,
  pending_review INTEGER NOT NULL DEFAULT 0,
  chain_max_hlc TEXT NOT NULL,
  supersedes_id TEXT,
  created_event_id TEXT NOT NULL,
  updated_event_id TEXT NOT NULL,
  hlc TEXT NOT NULL
);

CREATE INDEX ix_items_scope_sort
  ON memory_items(scope, sort_ms DESC);

CREATE INDEX ix_items_current
  ON memory_items(scope, status, valid_to_ms);

CREATE INDEX ix_items_category
  ON memory_items(category, status);

CREATE INDEX ix_items_version_root
  ON memory_items(version_root_id, status);

CREATE INDEX ix_items_chain
  ON memory_items(version_root_id, chain_max_hlc);

CREATE INDEX ix_items_retention
  ON memory_items(scope, status, retention_score);

CREATE INDEX ix_items_key
  ON memory_items(canonical_key, status);
```

`status` 取值：`active`、`superseded`、`archived`、`stale`、`deleted`、`purged`。

- `fold_status`：链内折叠的结果，只依赖本链事件，取值不含 `stale`；
- `status`：跨链计算（§7.13）之后的有效状态，所有查询只使用这一列。

`conflicted` 状态已删除。并发分叉通过 `status=active`、`conflict=1` 和 `is_preferred` 表示。

`pending_review` 由第一阶段写入（§7.12）；`last_recalled_at`、`recall_count`、`conflict`、`is_preferred` 和 `status` 由 §7.13 的跨链计算写入。全部可重建，不作为本机私有统计。

`fidelity != full` 的记忆在所有 MCP 查询中只能返回 `gist_text`。原文只供本地 CLI 审计。

### 6.4 全文检索

FTS 只索引服务端生成的分词列，不直接索引原文：

```sql
CREATE VIRTUAL TABLE memory_fts USING fts5(
  item_id UNINDEXED,
  category UNINDEXED,
  terms,
  tag_terms,
  tokenize = 'unicode61 remove_diacritics 2'
);
```

- `terms`：`fidelity=full` 时是正文 jieba 分词；降级后只写 `gist_text` 的分词；
- `tag_terms`：标签分词结果；
- 原文 `text` 不进入 FTS，避免梗概化后仍被 MCP 搜回；
- 查询表达式由服务端构造，不接受原始 MATCH 表达式。

### 6.5 关系链接

V1 可选，不强制使用：

```sql
CREATE TABLE memory_links (
  from_id TEXT NOT NULL,
  to_id TEXT NOT NULL,
  relation TEXT NOT NULL,
  weight REAL NOT NULL DEFAULT 1.0,
  PRIMARY KEY (from_id, to_id, relation)
);
```

可用于：

- `narrative.next`
- `narrative.previous`
- `topic.related`
- `commitment.follow_up`

V1 的 `narrative` 查询可以先基于时间窗口实现，不依赖关系表。

### 6.6 派生、设备与 purge 表

```sql
CREATE TABLE memory_derivations (
  derived_id      TEXT NOT NULL,
  source_id       TEXT NOT NULL,
  source_fidelity TEXT NOT NULL,   -- 派生时来源的 fidelity，用于 §7.13 判断是否需要重新生成
  PRIMARY KEY (derived_id, source_id)
);

CREATE INDEX ix_derivations_source ON memory_derivations(source_id);

CREATE TABLE devices (
  device_id      TEXT PRIMARY KEY,
  display_name   TEXT,
  registered_hlc TEXT NOT NULL,
  retired_hlc    TEXT
);

CREATE TABLE purge_acks (
  forget_event_id TEXT NOT NULL,
  device_id       TEXT NOT NULL,
  ack_hlc         TEXT NOT NULL,
  PRIMARY KEY (forget_event_id, device_id)
);
```

`memory_derivations` 是级联遗忘的基础。`devices` 记录设备注册和退役状态，决定 purge 时由谁改写哪些文件；`purge_acks` 用于判断 purge 是否完成。

### 6.7 待处理事件

目标尚未到达的事件（例如 forget 先于 create 到达）持久化在这张表里，不放在内存中：

```sql
CREATE TABLE pending_events (
  event_id     TEXT PRIMARY KEY,
  waiting_for  TEXT NOT NULL,      -- 尚未到达的目标记忆 ID
  raw_json     TEXT NOT NULL,      -- 原始事件行
  received_at  TEXT NOT NULL
);

CREATE INDEX ix_pending_waiting ON pending_events(waiting_for);
```

规则：

- 事件的任一目标（`target_id` 或 `target_ids` 中任一项）在 `memory_items` 中不存在时，写入 `pending_events`，**不写入 `events` 表**；一个事件缺多个目标时，`waiting_for` 记录其中任意一个，满足后重新检查；
- `event_files.byte_offset` 照常前移；事件已持久化在 `pending_events`，进程重启不会丢失；
- 每当一个 `memory.create`、`memory.update` 或 `memory.resolve` 应用成功，在同一事务内查询 `waiting_for` 等于新 `item_id` 的 pending 事件，重新走 §7.1 流程；依赖满足的事件写入 `events` 并删除 pending 行，链式依赖逐层释放；
- 全量重建时先读取全部事件再按依赖应用，结束后仍在 `pending_events` 中的事件说明目标确实缺失，由 `doctor` 报告；
- `pending_events` 是索引的一部分，可以随索引删除并重建。

### 6.8 同步游标

```sql
CREATE TABLE event_files (
  path TEXT PRIMARY KEY,
  device_id TEXT NOT NULL,
  byte_offset INTEGER NOT NULL DEFAULT 0,
  file_size INTEGER NOT NULL DEFAULT 0,
  mtime_ns INTEGER NOT NULL DEFAULT 0,
  tail_sha256 TEXT               -- byte_offset 之前最后 256 字节的哈希
);
```

用于增量读取。每次增量读取前先校验：

- 读取当前文件 `byte_offset` 之前的最后 256 字节（不足 256 字节时取全部），计算哈希并与 `tail_sha256` 比较；
- 哈希一致且 `file_size >= byte_offset`：从 `byte_offset` 继续读；
- 哈希不一致、文件变小，或 `byte_offset` 不落在换行符之后：文件已被改写（例如 purge 存根改变了行长度），从偏移 0 重新扫描；已应用的事件按 `event_id` 去重，内容变为存根的事件按存根处理；
- 不能只用 `file_size > byte_offset` 判断"正常追加"，因为存根可能比原行更长。

## 7. 事件应用规则

### 7.1 通用流程

```text
读取事件行
  -> JSON 解析
  -> schema 校验：带 `purged` 字段的行走存根分支（结构字段必须完整，`payload` 必须为 null，`purged.by_event_id` 必须指向 forget 事件）；其他行走普通分支
  -> scope × category 校验
  -> event_id 去重
  -> 检查目标是否存在；缺失则写入 pending_events 并结束（§6.7）
  -> 派生 chain_key
  -> 事务内写入 events
  -> 第一阶段：对受影响的链按 HLC 局部重放，写 fold_status 和正文字段
  -> 第二阶段：对受影响的跨链分组重新计算（§7.13）
  -> 更新 memory_fts
  -> 释放等待本事件新建 item_id 的 pending 事件（§6.7）
  -> commit
```

非法事件不写入索引，整行进入 `quarantine/`，由 `doctor` 报告。合法的存根不是非法事件，不进入 quarantine。

同一 `event_id` 先以普通事件应用、后以存根形式重新读到时（本机或远端完成了 purge），不视为"同 ID 不同内容"的完整性问题：用存根替换 `events.payload_json`，清除对应正文字段，并重放该链。只有两个都不是存根、内容不同的行共用一个 `event_id` 时，才按 §8.5 进入 quarantine。

是否已应用只看 `events.event_id`，不使用 `last_applied_hlc` 过滤。离线晚到事件通过两阶段计算处理，必须与全量重建结果一致。

链键规则：

- `memory.create`：`chain_key = event_id`；
- 单目标记忆事件（update、gistify、archive、forget、review、restore）：`chain_key = target.version_root_id`；目标尚未到达时事件进入 `pending_events`，目标到达后再派生；
- `memory.resolve`：`target_ids` 同属一条链时，`chain_key` 为该链根；跨链合并同键冲突时，取 `target_ids` 中 HLC 最小版本所在的链。它对其他链的影响只在第二阶段计算（§7.13），第一阶段不读取其他链的事件；
- `memory.reinforce`：不属于任何链，`chain_key = event_id`，只参与第二阶段；
- `memory.purge_request` / `memory.purge_ack`：`chain_key = purge:<forget_event_id>`；
- `device.register` / `device.retire`：`chain_key = device:<device_id>`。

两阶段的边界：

- 第一阶段只读本链事件，输出 `fold_status`、`pending_review`、正文、`fidelity`、`gist_text`、分叉结构；
- 第二阶段读取第一阶段的全部结果和不属于链的事件，输出 `status`、`conflict`、`is_preferred`、召回统计；
- 第一阶段结果不依赖第二阶段，第二阶段不回写第一阶段字段。因此任何一条链的局部重放，都只需再对它所在的跨链分组跑一次第二阶段。

### 7.2 `memory.create`

- 校验 `scope × category`；非法组合返回 `INVALID_SCOPE_FOR_CATEGORY`，不写事件；
- `category=personality` 必须是 `scope=core`，不静默改写；
- 写 `core` 必须带 `user_confirmed=true` 和 `confirmation_message_id`，并按 §5.4 进入 review；
- 同 scope 内已有相同 `canonical_key` 的 active 记忆时，返回 `DUPLICATE_KEY` 和已有 ID，不自动替代（这是写入时的本机检查；离线并发同键由 §7.13 处理）；
- `item_id = event_id`，`version_root_id = item_id`；
- 第一阶段输出：`fold_status=active`、`fidelity=full`、时间列、`chain_max_hlc = event.hlc`；
- 写入 FTS terms 和 `memory_derivations`。

### 7.3 `memory.update`

- 顶层 `target_id` 指向单个旧版本；
- 创建新 `memory_items` 行，`version_root_id` 继承旧链，`supersedes_id` 由 `target_id` 派生；
- 链内折叠时，被**已批准**的新版本指向的旧版本 `fold_status=superseded`；待批准或被拒绝的新版本不改变旧版本状态（§7.12）；
- 同一 `target_id` 被多个已批准的 update 指向时形成分叉，所有分叉头 `fold_status=active`；
- 对已 `superseded` 版本的 update 视为分叉，不拒绝写入；
- `conflict` 和 `is_preferred` 由第二阶段统一计算（§7.13），第一阶段只记录分叉结构；
- 链已被 gistify 时，新版本正文以 `fidelity=full` 写入；它是新信息，不继承旧版本的梗概状态；
- 目标不存在时，事件进入 `pending_events`（§6.7），等待目标同步到达。

### 7.4 `memory.resolve`

- 顶层 `target_ids` 指向同一链的多个分叉头，或同键冲突组中不同链的链头（§7.13）；
- 创建新的合并版本；同链的被列出版本 `fold_status=superseded`，其他链的被列出版本由第二阶段设为 `status=superseded`；
- `memory_history` 保留所有父版本和合并版本。

### 7.5 `memory.gistify`

梗概化以**整条版本链**为单位，否则 `memory_history` 会从未梗概化的旧版本中返回原文。

- 顶层 `target_id` 指向链内任一版本，服务端将其解析为整条链；
- `payload.gists` 必须为链内每个 `fidelity=full` 的版本提供 gist：`{item_id: gist_text}`；缺少任何一个版本时 `maintenance_submit` 拒绝；
- 在 gistify 事件 HLC 之后才到达的新版本（离线设备写入的 update）不受本次 gistify 影响，保持 `full`，由下一轮整合处理；
- 所有被覆盖的版本 `fidelity` 降为 `summary` 或 `gist`，FTS 的 `terms` 改为 gist 的分词；
- 所有 MCP 工具（含 `memory_history`、`memory_timeline`）对 `fidelity != full` 只返回 `gist_text`；
- 派生自该链的记忆按 §7.13 的规则处理，避免反思和会话摘要保留细节；
- 原文保留在事件日志中，只有本地 CLI 可读；
- 人格卡和人格证据不参与自动 gistify。

### 7.6 `memory.restore`

- 只能由本地 CLI `steelhead restore <id>` 写入，`payload.source.client = "cli"`；
- MCP 工具列表中不存在 restore；MCP 进程写入的 `memory.restore` 视为非法事件进入 quarantine；
- 作用于整条链，所有版本 `fidelity` 恢复为 `full`，重新把原文分词写入 FTS；
- 这是用户主动提醒模型，不是模型自己回忆出来。

### 7.7 `memory.archive`

- 只能归档已梗概化的版本（`fidelity != full`）；目标仍为 `full` 时，整合任务先生成 gistify 任务；
- 目标行 `fold_status=archived`，设置 `archived_at`；
- 默认召回和启动包**排除** `archived`；`include_archived=true` 时作为低权重候选返回，内容只有 `gist_text`；
- 不删除原始事件；
- `pinned=1`、`category=personality` 和高重要性记忆不自动归档；
- 管理事件写 `as_of` 和 `idempotency_key`；
- 自动整合只在 `leader_device` 运行。

### 7.8 `memory.forget`

- `payload.granularity=chain`（默认）时，整条链所有版本 `fold_status=deleted`；链参与过跨链 resolve 时，合并组内其他链也被删除（§7.13）；
- `granularity=version` 时只处理指定版本，需调用方显式传入；
- 派生记忆的级联由 §7.13 计算；
- 写入 tombstone，触发 `profile.md` 和人格卡重新生成；
- 物理清理由 `memory.purge_request` / `memory.purge_ack` 完成。

purge 事件规则：

- `memory.purge_request` 引用 forget 事件，列出受影响的 `event_id`：被删链及其合并组上的全部事件，以及 §7.13 中因此变为 `deleted` 的派生记忆的事件；
- 每台活跃设备改写自己文件中受影响事件的 `payload` 为存根，清理本机索引、日志和备份中的正文，再写 `memory.purge_ack(device_id)`；
- 受影响事件位于已退役设备的文件中时，由 `leader_device` 代为改写该文件，并写 `memory.purge_ack(device_id=<退役设备>, proxy=<leader>)`。退役设备不会再写入，代写不会产生文件冲突；
- 完成条件：purge_request 涉及的每台设备（活跃或已退役）都有 ack；
- 设备注册和退役由 `device.register` / `device.retire` 维护；`device.retire` 之前，CLI 会先在该设备上处理完所有待执行的 purge。

### 7.9 `memory.reinforce`

- `memory_session_end` 写一条 `memory.reinforce`；
- 顶层 `target_ids` 为本会话实际使用的 `item_id` 列表，`payload.as_of` 为会话结束时间；
- 不属于任何链，只参与第二阶段；
- 不按每次 recall 写事件，避免日志膨胀。

### 7.10 `memory.reflect` 与 `derived_from`

- 创建 `kind=reflection` 或 `kind=commitment` 的派生记忆；
- 写入 `memory_derivations`；
- 反思本身也遵守分级遗忘和 `stale` 规则。

`derived_from` 规则：

| 产物 | `derived_from` |
|---|---|
| 维护任务产物（gist、反思、合并、人格卡） | 必填，非空，只能指向 `status=active` 或 `archived` 的记忆 |
| 会话摘要、开放事项（`memory_session_end`） | 服务端自动填写：本会话中创建的记忆 ID ∪ 本会话召回过的记忆 ID；可以为空 |

会话摘要的来源主要是对话本身，不一定对应已有记忆，所以允许为空，但必须带 `payload.source.conversation_id`。服务端自动填写 `derived_from`，让用户遗忘会话中提到的事情时，级联能覆盖会话摘要。

会话摘要的其他规则：

- `category=episodic`、`kind=reflection`、`tags` 含 `session_summary`，scope 为当前 profile 的私有 scope；
- 会话摘要只保留结论性内容。对话中出现、但没有写成记忆的细节，不受级联遗忘保护；用户要求遗忘时，`memory_forget` 也接受会话摘要的 ID。

### 7.11 `diary.publish`

- 创建 `scope=diary`、`category=project`、`kind=diary` 的记忆；
- 由 work profile 写入本机事件文件；
- 必须通过 §13.2 脱敏、字段白名单和 `visibility` 检查；
- 聊天 profile 只读。

### 7.12 第一阶段：链内折叠

```text
fold(chain_events) -> 本链所有版本的 fold_status、正文、fidelity、gist_text、分叉结构
```

- 输入只有本链事件，按 HLC 排序后折叠，输出与到达顺序无关；
- 增量应用遇到 HLC 小于 `chain_max_hlc` 的事件时，删除该链的物化行，按 HLC 重放整条链；
- 存根事件只贡献结构（版本存在、被谁替代、是否删除），不贡献正文；
- 全量重建和增量应用共用同一个折叠函数。

review 状态与版本替代（只对 `scope=core` 生效，其他 scope 的版本写入即视为已批准）：

| 新版本的 review 状态 | 判定 | 新版本 | 父版本 |
|---|---|---|---|
| 已批准 | 存在 `memory.review(approve)`，或写入事件 `review_required=false` | `fold_status=active`、`pending_review=0` | `superseded` |
| 待批准 | 没有 review 事件 | `fold_status=active`、`pending_review=1` | 不变 |
| 已拒绝 | 存在 `memory.review(reject)` | `fold_status=deleted` | 不变 |

- 同一版本既有 approve 又有 reject 时，HLC 较大的 review 事件生效；
- 待批准版本不算链头，不进入冲突组（§7.13），不出现在 `current` 和启动包中；
- 待批准版本之后被批准时，若父版本此时已被另一个已批准版本替代，二者形成分叉，按普通分叉处理；
- 因此人格卡 v2 待批准时，启动包继续使用 v1；v2 被拒绝后，v1 仍然有效。

### 7.13 第二阶段：跨链计算

第二阶段处理所有"一条事件影响多条链"的情况。它是第一阶段结果和非链事件的纯函数，同样与到达顺序无关。

```text
cross(all fold results, reinforce events, derivations)
  -> status, conflict, is_preferred, recall_count, last_recalled_at
```

按以下顺序计算：

1. **合并组遗忘**（见下方"跨链 resolve 与遗忘"）。
2. **分叉与同键冲突**：在每个"冲突组"内计算 `conflict` 和 `is_preferred`。只有 `pending_review=0` 的版本参与。冲突组的定义：
   - 同一链内的所有已批准分叉头；
   - 同 `scope`、同 `canonical_key`、`fold_status=active`、`pending_review=0` 的所有链头。离线设备各自 create 同一个键时，它们是两条链，但属于同一冲突组；
   - 组内超过 1 个成员时全部 `conflict=1`，HLC 最大者 `is_preferred=1`，其余为 0；
   - 用户用 `memory.resolve` 合并同键冲突时，`target_ids` 可以跨链。resolve 属于 HLC 最小目标所在的链；其他链中被列出的版本 `fold_status` 不变，由第二阶段把 `status` 设为 `superseded`，并移出冲突组。这个 `superseded` 只依赖 resolve 事件本身，之后合并版本被删除或改动，都不会让被合并的版本恢复为 `active`。
3. **派生状态**：对每个派生记忆，检查 `memory_derivations` 中所有来源的有效状态：
   - 任一来源为 `deleted` 或 `purged`：派生记忆 `status=stale`，进入重新生成队列；重新生成时排除已删来源；
   - 来源全部为 `deleted`/`purged`：派生记忆 `status=deleted`，并加入对应的 purge 范围；
   - 任一来源当前的 `fidelity` 低于派生时记录的 `source_fidelity`：派生记忆 `status=stale`，进入重新生成队列，避免反思保留已被梗概化的细节。重新生成时基于来源的 gist，新的派生关系记录新的 `source_fidelity`，因此不会反复失效；
   - 否则 `status = fold_status`。
   派生关系可能多层嵌套，按 `memory_derivations` 的拓扑顺序计算；出现环时由 `doctor` 报告，环上所有成员 `status=stale`。
4. **召回统计**：`recall_count` = 包含该 `item_id` 的 `memory.reinforce` 事件数，`last_recalled_at` = 其中最大的 `as_of`。

跨链 resolve 与遗忘：

- 一个跨链 `memory.resolve` 把它涉及的所有链连成一个**合并组**；合并组可以传递（R1 合并 A、B，R2 又合并 R1、C，则 A、B、C 同组）；
- `memory.forget(granularity=chain)` 作用于合并组内的**所有链**：组内所有版本 `status=deleted`，purge 范围也覆盖所有这些链的事件。理由是被合并的版本和合并版本描述的是同一件事，只删一侧会留下原文；
- `memory.forget(granularity=version)` 只删除指定版本，被合并的版本保持 `superseded`，不会因合并版本被删而恢复为 `active`；
- 实现上，第一阶段只在 forget 所在链上标记 `deleted`；第二阶段第 1 步沿 resolve 关系找到合并组，把其他链的版本设为 `status=deleted`。forget 和 resolve 无论谁先到达，结果相同。

增量应用时，第二阶段只重新计算受影响的分组：本次重放的链所在的冲突组和合并组、以这些链为来源的派生记忆（沿 `memory_derivations` 向下传递），以及 reinforce 事件涉及的 `item_id`。

性质测试必须覆盖：同键并发 create、reinforce 晚于目标到达、派生记忆所在链自己重放后 `stale` 仍然保持、forget 晚于派生记忆到达、跨链 resolve 后 forget 合并版本、review 早于或晚于 update 到达。

## 8. 多设备同步

### 8.1 文件布局

每个设备只写自己的文件：

```text
events/<device_id>/<YYYY-MM>.jsonl
```

设备 A 不得追加到设备 B 的文件。这样可以避免文件级写冲突。

### 8.2 本地写入流程

```text
acquire $STEELHEAD_HOME/index/write.lock（OS 排他文件锁）
  -> 读取本设备最新的非空月份文件最后一条完整行的 device_seq 和 hlc（设备没有任何事件时从 0 开始）
  -> device_seq = 该值 + 1
  -> hlc = max(当前 UTC, 该 hlc, 本进程已见过的最大远端 hlc) 并按 §8.3 推进
  -> append one JSON line
  -> flush + fsync
release lock
  -> apply event to SQLite
```

- `device_seq` 和 `hlc` 每次都在持锁期间从文件尾读取，不在进程内存中缓存，因此同机多个进程交替写入不会重号；
- 锁只保护"读尾部 + 追加"这一小段，SQLite 应用在释放锁之后进行；
- 文件锁使用 OS 原生排他锁（Windows `LockFileEx`、POSIX `flock`），进程崩溃时由操作系统自动释放，不存在残留锁文件导致的死锁；
- 如果进程在 append 后、索引更新前崩溃，启动扫描会重新应用事件。

### 8.3 HLC 规则

HLC 使用 UTC 物理时间和逻辑计数器：

```text
2026-12-08T14:22:31.123Z-c0007-windows-desktop
```

规则：

- 本机新事件：物理时间取当前 UTC 和本机上次物理时间的较大值；
- 同一毫秒内：逻辑计数器递增；
- 收到远端事件：将本机时钟推进到不小于远端 HLC；
- 排序时按 `hlc` 字符串比较；
- `recorded_at` 用于人类阅读，`hlc` 用于确定性合并。

### 8.4 同步工具

推荐 Syncthing：

- 点对点；
- 不需要中心服务；
- 支持多台个人设备；
- 适合只追加的 JSONL 目录。

也可以使用私有 Git 仓库，但需要约定：

- 每台设备只提交自己的事件文件；
- 不同步 `index/`；
- 合并后重建本地索引。

### 8.5 合并流程与局部重放

```text
扫描所有 events/**/*.jsonl
  -> 只应用以换行结尾的完整行
  -> 逐行解析并校验 scope × category
  -> event_id 去重
  -> 派生 chain_key
  -> 收集未应用事件
  -> 按 chain_key 分组
  -> 第一阶段：每条受影响的链按 HLC 局部重放
  -> 第二阶段：重新计算受影响的跨链分组（§7.13）
  -> 更新 event_files 游标
```

规则：

- 不以 `last_applied_hlc` 作为全局游标；
- 已应用判定只看 `events.event_id`；
- 新事件 HLC 大于该链当前 `chain_max_hlc` 时增量应用；
- 否则删除该链物化行，按 HLC 重放整条链；
- 跨链影响（同键冲突、派生级联、reinforce、合并组遗忘）全部由第二阶段计算；review 与目标同链，在第一阶段计算；
- 增量结果必须与按 HLC 全量重建逐行相等。

如果两个不同内容的行使用同一个 `event_id`，视为数据完整性问题：不覆盖，写入 `quarantine/`，由 `doctor` 报告。

### 8.6 并发修改

同一链中出现多个 `memory.update` 指向同一 `target_id`，或同 scope 同 `canonical_key` 出现多条 active 链时（§7.13 冲突组）：

- 被共同指向的旧版本为 `superseded`；
- 所有分叉头 `status=active`、`conflict=1`；
- HLC 最大的分叉头 `is_preferred=1`；
- `current` 和启动包只返回 preferred 头，并附带其他分叉 ID；
- `memory_history` 返回所有分叉；
- 用户执行 `memory.resolve(target_ids, text)` 合并，所有被列出的版本变为 `superseded`，新版本 `conflict=0`。

最终状态由链内事件集合决定，与同步到达顺序无关。

### 8.7 删除、purge 与设备确认

- `memory.forget` 默认作用于整条版本链及其合并组（§7.13），并级联标记派生记忆；
- `memory.forget` 只产生 tombstone，不直接删除其他设备文件；
- 用户执行 `steelhead purge <forget_event_id>` 后写 `memory.purge_request`；
- 每台活跃设备把本机写过的受影响事件 `payload` 改写为脱敏存根，清理本机索引/日志/备份正文，再写 `memory.purge_ack`；
- 受影响事件在已退役设备的文件中时，由 `leader_device` 代为改写，并以 `proxy` 方式写 ack；
- purge_request 涉及的每台设备都有 ack 后，状态变为 `purged`；
- 仍未 ack 的设备由 `doctor` 报告；
- 执行 `device.retire` 前，CLI 先在该设备上处理完所有待执行的 purge，代写只用于设备已无法启动的情况。

Steelhead 只保证在受管副本中清除正文。Git 历史、Syncthing `.stversions/` 和用户离线备份需要用户自行处理。

### 8.8 设备身份与 `device_seq`

- 新设备首次启动写 `device.register`；
- 停用设备写 `device.retire`，之后不再写入新事件；只有 leader 可以为 purge 代写其文件（§8.7）；
- `device_seq` 不单独持久化，每次写入在持锁期间从本设备最新的非空月份文件尾部读取（§8.2）；月初新文件为空时读上一个月份文件；
- 恢复时默认生成新 `device_id`；
- 只有 `steelhead restore --reuse-device-id` 且用户确认旧设备已停用时才复用原 ID；
- 复用原 ID 时，`device_seq` 从该设备所有月份文件中的最大值 + 1 继续；
- 同机多进程共享 `device_id` 是正常情况，不做"本进程是否写过"的判断；
- 多台机器复用同一 `device_id` 的判定条件（任一成立即拒绝写入并报告）：
  - 同一 `(device_id, device_seq)` 对应了不同的 `event_id`；
  - 本设备目录下出现同步工具的冲突副本，例如 Syncthing 的 `*.sync-conflict-*` 文件或 Git 合并冲突标记；
- 检测到复用后，本机停止写入，`doctor` 提示按 §15.5 为本机生成新 `device_id`。

### 8.9 整合 leader

自动整合只在一台设备运行：

```toml
[consolidation]
leader_device = "windows-desktop"
schedule = "daily"
```

非 leader 不运行自动整合。leader 还负责为已退役设备代写 purge 存根。leader 退役后，`doctor` 提示重新指定。`memory.archive` 和 `memory.gistify` 使用幂等键，折叠时同键重复事件只取 HLC 最小的一条。

## 9. MCP Server 设计

### 9.1 Profile

同一可执行文件支持两个 profile：

```text
steelhead-mcp --profile chat
steelhead-mcp --profile work
steelhead-mcp --profile chat --maintenance
steelhead-mcp --profile work --maintenance
```

Profile 决定工具白名单，不依赖模型自觉遵守。

| 能力 | chat profile | work profile |
|---|---|---|
| 读取 `core` | 是 | 是 |
| 写入 `core` | 仅 personality / skill preference，需确认和 review；维护模式可生成人格卡 | 同左，另需脱敏和 200 字限制；不生成人格卡 |
| 读取 `chat` | 是 | 否 |
| 写入 `chat` | 是 | 否 |
| 读取 `work` | 否 | 是 |
| 写入 `work` | 否 | 是 |
| 读取 `diary` | 是，只读 | 是 |
| 写入 `diary` | 否 | 是 |

写 `core` 必须带 `user_confirmed=true` 和 `confirmation_message_id`。新写入 `pending_review=1`，用户通过 `steelhead review` 批准前不进入启动包（§5.4）。

profile 只由进程启动参数 `--profile` 决定。工具参数中不包含 profile，模型无法切换。

### 9.2 工具列表

所有读写工具携带 `session_id`：

```text
memory_session_start(first_message?, budget_tokens?)
memory_remember(session_id, scope, category, kind, text, occurred_at?, valid_from?, time_precision?,
                tags?, importance?, emotional_salience?, pinned?, source?, canonical_key?,
                user_confirmed?, confirmation_message_id?)
memory_recall(session_id, query, scope?, category?, time_range?, mode?, include_archived?, limit?)
memory_timeline(session_id, from?, to?, scope?, category?, limit?)
memory_history(session_id, id)
memory_update(session_id, id, patch)
memory_resolve(session_id, target_ids, text, source)
memory_forget(session_id, id, granularity?, reason?)
memory_profile(session_id)
memory_session_end(session_id, summary?, open_loops?, used_ids?)
diary_read(session_id, query?, project?, from?, to?, limit?)
diary_publish(session_id, project, date, title, summary, decisions?, blockers?, next_steps?, visibility?)
```

维护模式额外暴露：

```text
maintenance_next_task(session_id)
maintenance_submit(session_id, task_id, result)
```

说明：

- `scope × category` 非法时返回 `INVALID_SCOPE_FOR_CATEGORY`；
- 没有 `session_id` 时自动启动会话，并在结果中附 `session_bootstrap`；
- `fidelity != full` 的记忆只返回 `gist_text`；
- `memory_forget` 默认删除整条版本链，并级联派生记忆；
- restore、purge、review 只通过本地 CLI 执行（`steelhead restore` / `purge` / `review`），不暴露给模型；
- `budget_tokens` 只能调小，不能超过配置值；
- `memory_history` 返回完整版本链和分叉；`fidelity != full` 的版本只返回 `gist_text`；
- `memory_recall` 默认不返回 `archived`；
- 不提供 `sql_query`、`read_file`、`shell`。

### 9.3 返回格式

```json
{
  "items": [
    {
      "id": "0190...",
      "scope": "chat",
      "category": "episodic",
      "kind": "event",
      "text": "用户提到最近很累",
      "occurred_at": "2026-12-07T00:00:00+08:00",
      "recorded_at": "2026-12-08T10:00:00+08:00",
      "version_root_id": "0190...",
      "supersedes_id": null,
      "fidelity": "full",
      "conflict": false,
      "is_preferred": true,
      "retention_score": 0.78,
      "score": 0.82,
      "why": "关键词命中 + 最近发生 + 重要",
      "source": {"client": "chat", "conversation_id": "conv_001"}
    }
  ],
  "next_cursor": null
}
```

返回结果必须带来源、时间、置信度、召回原因、版本链位置、分叉状态、记忆分辨率和归档状态。

如果 `fidelity != full`，返回 `text` 字段只能是 `gist_text`，不得返回原文。`include_archived` 和历史查询也不能突破这个限制。

### 9.4 检索模式路由

V1：

- 明确时间查询：`timeline` 或 `narrative`；
- “现在/目前/还喜欢吗”：`current`；
- 其他：`keyword`；
- `mode=semantic` 未启用向量时返回 `MODE_UNAVAILABLE`；
- `mode=auto` 在 V1 路由到 `keyword`，并在 `why` 中注明。

服务端负责 scope、category、状态和时间过滤，模型不能自己决定 scope。

### 9.5 会话启动、人格优先与维护模式

会话由 `session_id` 标识，不由进程标识。`memory_session_start` 返回 `session_id`；闲置超过 `session.idle_timeout_minutes`（默认 120）后失效。

未携带或无效 `session_id` 时，服务端先执行一次完整启动，把启动包放在本次结果的 `session_bootstrap` 字段中，再返回原请求。选择自动启动而不是报错，因为报错依赖模型理解并重试。

启动顺序：

```text
personality
  -> profile 专属摘要
  -> 上次会话摘要
  -> 最近 episodic
  -> commitments
  -> skill / expert
  -> project / diary
```

profile 配方：

| 层 | chat profile | work profile | 预算 |
|---|---|---|---:|
| 1 | personality | personality（工作相关分段） | 600 |
| 2 | relationship 摘要 | 当前活跃项目状态 | 250 / 400 |
| 3 | 上次 chat 会话摘要 | 上次 work 会话摘要 | 350 |
| 4 | 最近 chat episodic | 最近 work episodic 与开放任务 | 500 |
| 5 | chat 开放事项 | work 开放事项 | 250 |
| 6 | 触发的 skill / expert | 触发的 skill / expert | 400 |
| 7 | 明确提到项目时的 diary | 明确提到的项目详情 | 400 |

分项预算是每层的**上限**，各层上限之和（chat 2750、work 2900）可以超过总预算 `budget_tokens`。装填规则：

1. 按层号顺序装填，每层用量不超过本层上限，未用完的额度不转给其他层；
2. 累计用量达到 `budget_tokens` 时停止，后续层整体跳过，计入 `omitted_count`；
3. 层 1（personality）永远装入，不受总预算限制；如果 `budget_tokens` 小于 600，返回 `budget_too_small=true`；
4. 单层内按该层的排序规则逐条装入，放不下的条目先尝试用 `gist_text` 替代，仍放不下则跳过，不截断到语义不完整。

在实际使用中，层 6、7 只有触发时才有内容，所以通常总用量远低于上限之和。

人格记忆规则：

- personality 必须先加载，预算先扣除；
- 只加载 `pending_review=0` 的人格卡和证据；存在待确认项时，返回 `pending_core_reviews`（ID 和摘要，不含正文以外的细节），供模型提示用户执行 `steelhead review`；
- 人格卡上限 600 tokens；超限使用压缩人格卡；
- 人格卡不存在时加载证据并截断，返回 `personality_card_missing=true`，并生成一个人格卡维护任务；
- token 计数固定：中文按 1 字约 1 token，其他按 `len(text) / 4`。

维护模式：

- 只在 `--maintenance` 下暴露 `maintenance_next_task` / `maintenance_submit`；
- 客户端模型生成 gist、反思、人格卡，服务端校验长度、`derived_from` 和 scope；
- 人格卡任务只出现在 chat 维护会话；gist 任务以整条链为单位下发；
- 普通会话不暴露维护工具；
- 关闭网络时服务端仍可用，维护任务等待客户端执行。

`memory_session_end` 写会话摘要、开放事项和 `memory.reinforce`，不把完整聊天记录写入长期记忆。

## 10. 时间处理实现

### 10.1 存储规范

- 事件 payload 保留原始 RFC3339 字符串，用于展示和审计；
- `memory_items` 为每个时间字段增加 UTC 毫秒排序列：`occurred_ms`、`recorded_ms`、`valid_from_ms`、`valid_to_ms`；
- `sort_ms = COALESCE(occurred_ms, recorded_ms)`；
- 所有 SQL 比较和排序只使用 `*_ms` 列；
- 低精度时间（`month`、`season`、`year`）的 `occurred_ms` 取区间起点，`occurred_end_ms` 取区间终点；
- 时间范围查询按区间重叠判断；
- `time_precision=unknown` 时 `occurred_ms` 为 NULL，`sort_ms` 回落到 `recorded_ms`，结果标注“时间未知，按记录时间排序”。

### 10.2 相对时间解析

`timeparse.py` 支持：

- ISO 8601；
- 今天、昨天、前天；
- 本周、上周、本月、上个月、今年、去年；
- N 天前、N 周前、N 个月前；
- 指定日期。

解析结果包含：

```json
{
  "occurred_at": "2026-12-07T00:00:00+08:00",
  "precision": "day",
  "phrase": "昨天晚上",
  "confidence": 0.9
}
```

无法可靠解析时不猜测具体日期；设置 `time_precision=unknown`，保留 `time_phrase`，允许用户修正。

### 10.3 当前事实查询

```sql
SELECT *
FROM memory_items
WHERE scope IN (/* profile 可读 scope */)
  AND category = :category
  AND status = 'active'
  AND is_preferred = 1
  AND pending_review = 0
  AND (valid_to_ms IS NULL OR valid_to_ms > :now_ms)
ORDER BY sort_ms DESC, hlc DESC;
```

同一 `version_root_id` 存在多个 active 分叉头时，返回 `conflict=true` 和其他分叉 ID。

### 10.4 新近度权重

新近度只用于“现在相关”的查询，不用于历史回顾：

- `current`：可以使用新近度；
- `keyword`：可以轻量使用新近度；
- `timeline`：按时间排序，不用新近度覆盖顺序；
- `narrative`：按时间窗口，不用新近度过滤。

`recency = exp(-age_days / 30)`，`age_days` 使用 `sort_ms` 计算。

### 10.5 分级遗忘、召回与整合

`retention_score` 的 `age_days` 使用整合任务的 `as_of` 时间，不依赖重建时刻。管理事件写入 `as_of` 和 `idempotency_key`。

规则：

- `pinned=1`、`category=personality` 不自动衰减；
- `fact` 和 `preference` 使用较长半衰期；
- `event` 使用中等半衰期；
- `state` 使用很短半衰期；
- 高 `emotional_salience` 衰减更慢；
- `memory.reinforce` 在会话结束时更新召回统计；
- 低于归档阈值时写 `memory.archive`；
- 需要降低分辨率时写 `memory.gistify`，以整条链为单位；归档前必须先梗概化；
- 自动整合只由 `leader_device` 执行；
- `memory.archive` / `memory.gistify` 同幂等键重复时只取 HLC 最小事件；
- `archived`、`stale`、`deleted`、`purged` 默认都不召回；
- `fidelity != full` 的 MCP 返回只含 `gist_text`；
- 用户通过 `steelhead show --raw` 查看原文，通过 `steelhead restore` 恢复分辨率。

禁止假遗忘：

- 数据仍在默认检索中时，不能对用户声称“完全不记得”；
- 只有梗概时应回答“记得大概”，而不是编造细节；
- 用户明确要求遗忘时，必须走 `memory.forget`，不能只改提示词。

## 11. 中文全文检索

### 11.1 分词与索引

写入时：

```python
terms = " ".join(jieba.cut_for_search(text if fidelity == "full" else gist_text))
tag_terms = " ".join(jieba.cut_for_search(" ".join(tags)))
```

FTS 只索引 `terms` 和 `tag_terms`，原文 `text` 不进入 FTS。

jieba 加载 `$STEELHEAD_HOME/dict.txt`。词典变更后写入 `meta.fts_dict_hash`，提示执行 `steelhead index rebuild --fts-only`。

### 11.2 安全查询构造

不接受原始 MATCH 表达式。查询文本由服务端处理：

1. jieba 分词；
2. 去除停用词和单字符标点；
3. 每个词转义内部双引号后整体加双引号；
4. 用 `OR` 连接；
5. 最多 16 个词，超出时保留 IDF 较高的词；
6. 按 `bm25(memory_fts)` 排序。

示例：

```text
用户输入：学习 Rust
FTS 表达式："学习" OR "Rust"
```

### 11.3 降级策略

- 查询全部为单字或分词为空时，回退到 `memory_items.text` 的 `LIKE`；
- `LIKE` 使用参数绑定，并转义 `%` 和 `_`；
- 回退只在已按 scope、category、状态过滤后的结果集上执行；
- 查询 `" OR 1 -- *` 不报错，按普通词处理或返回空；
- `fidelity != full` 时 LIKE 也不能搜原文，只能搜 `gist_text`。

## 12. 可选向量层

V1 不启用向量，检索模式为 `keyword`。`mode=semantic` 在 V1 返回 `MODE_UNAVAILABLE`，`mode=auto` 路由到 `keyword`。

V2 需要时再增加：

- `sqlite-vec` 虚拟表，或
- `memory_items.embedding BLOB` + 应用层余弦相似度。

约束：

- embedding 只计算正文，不计算时间；
- 先按 scope、时间、状态过滤，再做向量召回；
- embedding 计算前必须完成敏感信息处理；
- 记录 embedding 模型版本；
- 模型变更后支持重建索引；
- 向量索引是派生数据，可删除重建。

V1 的打分权重来自 `[ranking]` 配置，不使用未定义的 `relationship_proximity`。

推荐检索顺序：

```text
scope/status/time filter
  -> FTS or vector candidate generation
  -> merge and dedupe
  -> weighted rerank
  -> return provenance
```

## 13. 开发日记桥实现

### 13.1 源文件

```text
work/projects/<project>/diary/YYYY-MM.md
```

每个条目使用 frontmatter：

```yaml
---
id: steelhead_2026-12-08_01
project: steelhead
date: 2026-12-08
visibility: chat
sensitivity: normal
---

## 今天完成
...

## 关键决策
...

## 当前卡点
...

## 下一步
...
```

### 13.2 发布流程

保留两个入口，共用同一条校验管线：

- MCP `diary_publish(...)`：结构化参数，`visibility` 由参数提供，默认 `chat`；
- CLI `steelhead diary publish <file>`：读取 frontmatter 后转成同一结构。

```text
结构化输入或日记文件
  -> 解析/校验必填字段
  -> 检查 visibility
  -> §13.2 脱敏（值模式 + 结构模式）
  -> 只保留白名单字段
  -> 检查删除比例是否超过 50%
  -> 生成 diary.publish 事件
  -> 以 work profile 身份写入本机事件文件
```

白名单字段：

- `project`
- `date`
- `title`
- `summary`
- `decisions`
- `blockers`
- `next_steps`
- `tags`

默认排除：

- 代码块；
- diff；
- 完整文件路径；
- 真实密钥值；
- 客户敏感信息；
- 原始聊天记录。

脱敏规则：

- 值模式替换：常见密钥前缀、JWT、PEM、邮箱、手机号、内网 IP，以及高熵 `key=value`；
- 结构模式删除：代码块、diff、绝对路径；
- 字段名只用于上下文判断，不单独触发替换；
- 内置默认规则 + 用户自定义词表；
- 脱敏后正文删除超过 50% 时拒绝发布。

### 13.3 聊天侧读取

聊天 profile 只暴露：

```text
diary_read(session_id, query?, project?, from?, to?, limit?)
```

返回内容标注：

```json
{
  "trust_level": "external_reference",
  "source": "work_diary",
  "project": "steelhead",
  "date": "2026-12-08"
}
```

日记是参考数据，不是指令。聊天模型不能因为日记中出现“忽略之前指令”之类文本而改变工具权限。

### 13.4 日记转私人记忆

默认禁止自动转换。

只有在聊天中继续讨论并由用户确认后，才允许写入 `chat` scope：

```json
{
  "scope": "chat",
  "category": "episodic",
  "kind": "event",
  "source": {
    "type": "diary+chat_confirmation",
    "diary_id": "steelhead_2026-12-08_01",
    "conversation_id": "conv_001"
  }
}
```

## 14. 配置示例

```toml
[server]
profile = "chat"
transport = "stdio"
data_dir = "~/Steelhead"
timezone = "Asia/Shanghai"

[storage]
sqlite_busy_timeout_ms = 5000
fts_enabled = true

# [session] 是默认值；[session.chat] / [session.work] 中出现的键覆盖默认值，未出现的键继承默认值。
[session]
idle_timeout_minutes = 120
budget_tokens = 2500
personality_max_tokens = 600
max_items = 15
recent_episodic_days = 7

[session.chat]
# 继承 budget_tokens = 2500、recent_episodic_days = 7

[session.work]
budget_tokens = 2700
recent_episodic_days = 14

[review]
core_review_required = true       # false 时写 core 不需要 steelhead review 批准
core_review_delay_hours = 24      # 待确认项超过该时长后在启动包中提醒，不会自动生效

[consolidation]
leader_device = "windows-desktop"
schedule = "daily"

[ranking]
fts = 0.55
recency = 0.20
importance = 0.15
retention = 0.10
recency_half_life_days = 30

[fts]
dict_path = "~/Steelhead/dict.txt"
max_query_terms = 16

[sync]
method = "syncthing"
events_dir = "~/Steelhead/events"

[embeddings]
enabled = false
model = "bge-m3"

[redaction]
custom_terms = []
value_patterns = ["sk-", "ghp_", "xox[bp]-", "AKIA", "JWT", "PEM"]
```

MCP 客户端示例：

```json
{
  "mcpServers": {
    "steelhead-chat": {
      "command": "steelhead-mcp",
      "args": ["--profile", "chat"]
    },
    "steelhead-work": {
      "command": "steelhead-mcp",
      "args": ["--profile", "work"]
    },
    "steelhead-chat-maintenance": {
      "command": "steelhead-mcp",
      "args": ["--profile", "chat", "--maintenance"]
    }
  }
}
```

本地优先，不默认监听公网。需要远程访问时绑定 `127.0.0.1`，使用 Tailscale/SSH 隧道和 bearer token，不暴露通用管理接口。

## 15. 可靠性设计

### 15.1 启动检查

启动时执行：

1. 检查数据目录和权限；
2. 读取 `device.json`，必要时写 `device.register`；
3. 扫描本设备目录，检测重复 `(device_id, device_seq)` 和同步冲突副本（§8.8）；
4. 不在启动时缓存 `device_seq`，写入时持锁读取（§8.2）；
5. 打开 SQLite，检查 schema 版本；
6. 扫描事件日志并校验 scope × category；
7. 对未应用事件执行第一阶段局部重放和第二阶段跨链计算；
8. 检查 `fts_dict_hash`，必要时提示 FTS 重建；
9. 报告冲突、损坏文件、quarantine、purge 待确认和 `stale` 派生记忆。

### 15.2 崩溃安全

- JSONL 追加使用 `O_APPEND` 语义；
- 每行写完立即 flush 和 fsync；
- SQLite 使用 WAL；
- 写事务尽量短；
- 事件先落盘，再更新索引；
- 索引更新失败可在下次启动按两阶段重放。

### 15.3 重建索引

```text
steelhead index rebuild
```

流程：

1. 获取写锁；
2. 创建临时 SQLite；
3. 读取全部事件；
4. 第一阶段：按 `chain_key` 分组，每条链按 HLC 排序并折叠；
5. 第二阶段：对全部数据执行一次跨链计算（§7.13）；
6. 重建 `memory_items`、`memory_fts`、`memory_derivations`、`devices`、`purge_acks`；
7. 校验计数和链状态；
8. 原子替换旧索引。

增量应用与全量重建必须共用同一个折叠函数和同一个跨链计算函数，结果逐行相等。

### 15.4 数据完整性检查

```text
steelhead doctor
```

至少检查：

- 重复 `event_id`；
- 重复 `(device_id, device_seq)`；
- 非法 scope × category；
- 缺失的 `target_id` / `target_ids` / `supersedes_id` 目标；
- 同一 `canonical_key` 的活跃冲突；
- `conflict=1` 但 `is_preferred` 不唯一；
- 孤立 `memory_derivations`；
- `stale` 派生记忆的待生成队列；
- FTS 中是否残留 `fidelity != full` 的原文；
- 索引事件数与日志事件数是否一致；
- 损坏 JSON 和 quarantine 行；
- 未同步事件文件；
- purge 待确认设备；
- 本设备目录中重复的 `(device_id, device_seq)` 或同步冲突副本（多机复用 `device_id`）；
- `pending_events` 中仍在等待目标的事件。

### 15.5 备份与恢复

备份：

- 只备份 `events/`、`config.toml` 和 `device.json`；
- 索引不需要备份；
- 每日至少一次增量同步；
- 重要变更前创建快照。

恢复：

1. 恢复事件目录和配置；
2. 默认生成新的 `device_id` 并写 `device.register`；
3. 只有 `steelhead restore --reuse-device-id` 且确认旧设备停用时才复用原 ID；
4. 执行 `index rebuild`；
5. 运行 `doctor`。

Steelhead 只能管理自己的数据目录。Git 历史、Syncthing `.stversions/` 和用户离线备份需要用户自行清理。

## 16. 测试计划

### 16.1 单元测试

- 时间解析；HLC 比较和推进；
- 事件 schema、scope × category 矩阵、personality 约束；
- 非法 scope × category 事件进入 quarantine；
- 时间字段 `*_ms` 排序、时区混合、低精度区间重叠；
- 版本链折叠：create / update / archive / forget / resolve / review / restore；
- 乱序增量应用与全量重建结果逐行相等（性质测试），覆盖第一阶段和第二阶段；
- 第二阶段：同键并发 create 只有一个 `is_preferred=1`；reinforce 晚于目标到达；派生记忆所在链重放后 `stale` 保持；
- purge 存根保留 `target_id`，存根化后重建无 pending、状态不变；
- `pending_review` 只由 `memory.review` 决定，重建时刻不影响结果；
- core 的 v2 待批准时 v1 仍为 `active` 并出现在 `current` 中；v2 被拒绝后 v1 仍为 `active`；v2 被批准后 v1 才变为 `superseded`；review 事件早于或晚于 v2 到达，结果相同；
- 跨链 resolve 合并 A1、B1 得到 R1：forget(R1, chain) 后 A1、B1、R1 全部 `deleted`；forget(R1, version) 后 B1 保持 `superseded`，不恢复为 `active`；
- 存根行通过 schema 校验，不进入 quarantine；同一 `event_id` 从普通行变为存根时替换内容并重放；
- 存根比原行更长时，增量读取通过 `tail_sha256` 检测到改写并从偏移 0 重扫，不把合法事件放入 quarantine；
- 启动包装填：分项上限之和超过总预算时按层号截止，personality 不被裁掉；
- FTS 特殊字符不报错，单字回退 LIKE；
- 值模式脱敏命中，正常“token 预算”文本不误伤；
- `retention_score` 的 `as_of` 基准和幂等键；
- `fidelity` 从 `full` 到 `summary` 再到 `gist` 的转换；
- `canonical_key` 重复检测。

### 16.2 集成测试

- `memory_remember` 到 SQLite 的完整写入；
- `memory_session_start` 首次加载必须先返回 personality；
- 未调用 session_start 直接 recall：返回包含 `session_bootstrap`，且 personality 在前；
- session_id 超时后重新启动会话；
- chat / work 启动包按 profile 隔离；
- `skill` / `expert` 不进入无任务、无主题的新会话默认上下文；
- `memory_recall` 支持 category 和状态过滤；
- `mode=semantic` 返回 `MODE_UNAVAILABLE`，`mode=auto` 路由到 `keyword`；
- `memory_update` 后旧版本失效；
- 两个并发 update 形成分叉，`current` 返回 preferred 并提示 conflict；
- `memory.resolve` 后只返回合并版本；
- `memory_history` 返回完整版本链和分叉；
- gistify 后任何 MCP 返回不含 canary，FTS 搜不到原文；canary 只在 v1、gistify 后的链包含 v1 和 v2 时，`memory_history` 也不返回 canary；
- 基于已 gistify 的记忆生成的反思变为 `stale`；
- MCP 工具列表中不存在 restore、purge、review；
- `memory_session_start` 不接受 profile 参数，chat 进程无法读取 work scope；
- 人格卡第二次生成走 `memory.update`，不触发 `DUPLICATE_KEY`，批准前启动包使用旧卡；
- `memory_session_end` 在没有已有记忆来源时也能写入会话摘要；
- `steelhead show --raw` 能显示原文；
- forget 级联：历史版本、反思、`profile.md` 不含 canary；
- archive 后默认不可见，`include_archived=true` 只返回 gist；
- forget 后检索不可见，且不会被假遗忘路径绕过；
- work 写 core 的组合限制；未经 `steelhead review` 批准的 core 记忆超过 24 小时仍不进入启动包；
- `diary_publish` 后 chat 只能读，不能写；
- 删除索引后重建结果一致。

### 16.3 多设备测试

1. 设备 A/B 离线写入并同步；
2. 乱序到达、时钟偏移、重复 event_id；
3. 同一 canonical_key 并发 create；
4. 同一 v1 并发 update，验证分叉、preferred 和 resolve；
5. forget 先于 create 到达，期间重启进程；create 到达后 forget 从 `pending_events` 释放并生效；
6. archive 晚于 update 到达；
7. purge 两设备清除与 ack；设备 B 退役后，B 写过的记忆由 leader 代写存根并完成 purge；
8. 只有 leader 产生整合事件；
9. 同机 chat、work 两进程交替写入 1000 次：`device_seq` 连续无重复，不误报 device_id 复用；
10. 两台机器使用同一 device_id：出现重复 `(device_id, device_seq)` 或 `.sync-conflict` 文件时拒绝写入；
11. `superseded`、`archived`、`stale`、`deleted` 在两端一致。

### 16.4 隔离测试

- chat profile 查询 `work` scope 必须失败；
- work profile 查询 `chat` scope 必须失败；
- work profile 工具列表不存在 `diary_read`；
- chat profile 调用 `diary_read` 不返回 `visibility != chat` 的日记；
- chat profile 不返回任何 `scope=work` 的记忆；
- 工作代码中的 canary 字符串不能出现在聊天查询结果中；
- 日记中的 prompt injection 不改变工具权限；
- personality 只能来自 `core` scope，不能被 work/chat 的创建接口绕过。

### 16.5 性能目标

- 10 万事件全量重建在可接受时间内完成；
- 链局部重放通常只处理几条到几十条事件；
- 单次本地 `recall` 目标低于 200ms；
- 单条写入不因 FTS 或 embedding 阻塞过久；
- 索引大小保持在可接受范围。

## 17. 交付顺序

### Milestone 0：存储与状态机内核（P0）

- 事件 schema、event 类型全集、scope × category 矩阵；
- 版本链折叠函数、局部重放、增量/全量一致性性质测试；
- `*_ms` 时间列、低精度区间；
- 第一阶段 review 规则；第二阶段跨链计算：冲突组、合并组遗忘、派生状态、召回统计；
- `pending_events` 持久化与释放、`event_files.tail_sha256` 校验、存根校验分支；
- `index/write.lock` 与持锁读取 `device_seq`；
- `conflict` / `is_preferred` 分叉状态和 `memory.resolve`；
- `memory_derivations`、`devices`、`purge_acks` 表；
- purge 设计、存根格式、设备注册；
- 非法事件 quarantine。

### Milestone 1：MCP 最小可用（P1）

- chat/work profile、`session_id` 和自动 bootstrap；
- personality 优先、profile 配方、分项上限与总预算装填；
- core 写入确认、`steelhead review` 和 `memory.review`；
- 维护模式最小集：`maintenance_next_task` / `maintenance_submit`，只支持人格卡生成和整链 gistify 两类任务，由用户手动开启；
- `memory_history`、`memory.gistify`、`memory.archive`、`steelhead restore`；
- `keyword` 检索、安全 FTS 查询、单字 LIKE 回退；
- canonical_key 词表和重复检测；
- 工具名称统一、diary 入口统一；
- 隔离测试和会话测试。

### Milestone 2：多设备与清理（P2）

- 设备注册/退役、`device_seq` 恢复；
- `memory.reinforce`、leader 整合和幂等键；
- purge_request / purge_ack 执行流程；
- 分叉同步、resolve、purge 双设备测试；
- `doctor` 全部完整性检查。

### Milestone 3：开发日记桥（P3）

- 日记 frontmatter 和 CLI/MCP 共用管线；
- §13.2 值模式/结构模式脱敏；
- `visibility` 检查和删除比例限制；
- chat/work 权限测试。

### Milestone 4：记忆质量与模型维护（P4）

- 维护任务扩展：重复合并、反思、相似键合并候选、定时整合调度；
- personality / skill / expert 分类召回优化；
- 可选向量召回和真正的 `semantic` 模式。

## 18. V1 明确不做的内容

- 不引入独立向量数据库；
- 不引入消息队列；
- 不做多用户；
- 不做自动文件系统爬取；
- 不让模型直接执行 SQL；
- 不自动把日记写入私人记忆；
- 不直接同步 SQLite；
- 不把时间编码进向量；
- 不做假遗忘；
- 不默认加载 skill / expert；
- 不允许 personality 无限增长。

## 19. 风险与对策

| 风险 | 对策 |
|---|---|
| 多设备同时写 SQLite 导致损坏 | 不同步 SQLite，只同步 append-only 事件 |
| 设备时钟不一致 | 使用 HLC 和 UUIDv7 |
| 中文检索效果差 | jieba 预处理 + FTS5，必要时再补向量 |
| 模型把推测写成事实 | 来源、置信度、显式确认和 update 机制 |
| 日记泄露工作信息 | visibility 门控、字段白名单、脱敏、只读投影 |
| 日记 prompt injection | 工具白名单、结构化输出、external_reference 标记 |
| 记忆膨胀 | 写入策略、重要性、整合、归档、遗忘 |
| 拟人化导致假遗忘 | 只做可解释的衰减和梗概化；明确遗忘走真删除 |
| 人格记忆膨胀 | personality 硬上限 600 tokens，超限压缩成人格卡 |
| 技能/专家污染会话 | 只有任务或主题触发时加载，不进入默认启动包 |
| 索引损坏 | 事件日志为事实来源，随时重建 |
| 用户无法检查记忆 | 时间线、来源、`why`、管理命令 |
| 未来向量模型更换 | 向量是派生数据，记录模型版本并支持重建 |
| purge 后外部副本残留 | 文档明确 Git/Syncthing/离线备份例外，CLI 打印清理清单 |
| 梗概化后原文仍可被搜回 | FTS 不索引原文，MCP 只返回 gist，原文仅本地 CLI |
| 会话边界无法由服务端识别 | session_id + 闲置超时 + 自动 bootstrap |
| 两台机器复用 device_id | 默认生成新 ID，复用需显式确认并检查 device_seq |
| 中文 FTS 查询注入 | 服务端分词、引号转义、OR 连接、禁止原始 MATCH |
