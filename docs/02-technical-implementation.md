# Steelhead 技术落地文档

- 状态：Draft v0.1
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
- 多进程写入依赖 SQLite WAL、`busy_timeout` 和短事务。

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
  snapshots/
    profile.md
  quarantine/
  backups/
  logs/
```

规则：

- `events/` 是事实来源，需要同步；
- `index/` 是本机缓存，不同步；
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
| `memory.forget` | 用户明确遗忘；默认作用于整条版本链并级联派生记忆 |
| `memory.reflect` | 生成一条反思或会话摘要 |
| `memory.purge_request` | 发起物理清理，列出受影响事件 |
| `memory.purge_ack` | 设备确认已清除目标正文 |
| `device.register` | 设备注册 |
| `device.retire` | 设备退役 |
| `diary.publish` | 发布一条开发日记投影 |

### 5.2 事件信封

每条事件是一行 UTF-8 JSON。`scope` 和 `category` 必须是合法组合；`source` 固定在 `payload` 内。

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

- 顶层结构字段：`event_id`、`device_id`、`device_seq`、`hlc`、`recorded_at`、`event_type`、`scope`、`category`、`kind`、`payload`；
- `payload.source`：来源追踪，不能为空；
- `payload.canonical_key`：受控词表中的事实键，可选；
- `payload.target_id`：单目标管理事件的目标记忆 ID；
- `payload.target_ids`：`memory.resolve` 的多个父版本 ID 数组；
- `payload.derived_from`：派生记忆的来源 ID 数组，派生记忆必填；
- `payload.granularity`：`memory.forget` 的 `chain` 或 `version`，默认 `chain`；
- `payload.gist_text`：`memory.gistify` 生成的摘要或梗概；
- `payload.as_of`：管理事件计算保留分数时使用的时间；
- `payload.idempotency_key`：管理事件的幂等键；
- `payload.user_confirmed`：写 `core` 时必须为 `true`；
- `payload.confirmation_message_id`：用户确认消息 ID。

以下字段是应用事件后生成的派生字段，不出现在事件中：

- `version_root_id`：聚合整条版本链；
- `fidelity`：`full`、`summary` 或 `gist`；
- `conflict`：是否有并发分叉头；
- `is_preferred`：分叉头中 HLC 最大者；
- `supersedes_id`：由 `target_id` 派生到 `memory_items`。

`scope` 为 `core`、`chat`、`work`、`diary`；`category` 为 `personality`、`relationship`、`episodic`、`skill`、`expert`、`project`；`kind` 为 `event`、`fact`、`preference`、`commitment`、`reflection`、`state`、`diary`。

### 5.3 事件不可变与 purge 例外

事件的结构字段（`event_id`、`device_id`、`device_seq`、`hlc`、`event_type`、`scope`、`category`、`kind`、`target_id`）写入后不可修改。

普通操作只追加事件：

- 修改记忆 = `memory.update`；
- 并发合并 = `memory.resolve`；
- 自然遗忘 = `memory.gistify` 或 `memory.archive`；
- 用户恢复 = `memory.restore`；
- 会话强化 = `memory.reinforce`；
- 明确遗忘 = `memory.forget`；
- 反思摘要 = `memory.reflect`；
- 开发日记 = `diary.publish`。

唯一允许的改写是 purge：由原写入设备把自己文件中的受影响事件的 `payload` 替换为脱敏存根。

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

存根保留结构字段，因此依赖关系、`device_seq` 连续性和 tombstone 目标仍然成立，重建不会产生永久 pending。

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

`core` 写入必须带 `user_confirmed=true` 和 `confirmation_message_id`。新写入默认 `pending_review=1`，在 `core_review_delay_hours`（默认 24）内不进入启动包，用户通过 `steelhead review` 确认后生效。work profile 写 `core` 还需通过 R17 脱敏规则和单条 200 字长度限制。

人格记忆规则：

- 单条 `category=personality` 记忆是证据；
- 人格卡是一条 `category=personality`、`kind=reflection`、`canonical_key=personality.card` 的派生记忆；
- 人格卡按 `communication`、`values`、`boundaries`、`ai_persona`、`work_style` 分段，`derived_from` 列出证据 ID；
- 启动包优先加载人格卡；人格卡不存在时加载证据并截断到 600 tokens，返回 `personality_card_missing=true`；
- 人格卡不参与自动 `gistify` 或 `archive`。
- 人格卡由 `maintenance_submit` 生成，必须带 `derived_from`，不走普通用户写 core 的 `user_confirmed` 路径。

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
  chain_key TEXT NOT NULL,
  payload_json TEXT NOT NULL,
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

`events` 表是事件日志的本地应用副本，便于审计和重建。JSONL 仍是事实来源。`chain_key` 由 `target_id` / `target_ids` / `version_root_id` 派生，不写入事件 JSON。设备事件使用 `device:<device_id>`，purge 事件使用 `purge:<forget_event_id>`，`memory.reinforce` 和独立反思使用事件自身 ID。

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

`conflicted` 状态已删除。并发分叉通过 `status=active`、`conflict=1` 和 `is_preferred` 表示。

`last_recalled_at` 和 `recall_count` 由 `memory.reinforce` 派生，可重建；不再作为本机私有统计。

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
  derived_id TEXT NOT NULL,
  source_id  TEXT NOT NULL,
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

`memory_derivations` 是级联遗忘的基础。`devices` 定义“所有注册且未退役设备”，`purge_acks` 用于判断 purge 是否完成。

### 6.7 同步游标

```sql
CREATE TABLE event_files (
  path TEXT PRIMARY KEY,
  device_id TEXT NOT NULL,
  byte_offset INTEGER NOT NULL DEFAULT 0,
  file_size INTEGER NOT NULL DEFAULT 0,
  mtime_ns INTEGER NOT NULL DEFAULT 0
);
```

用于增量读取；如果文件被截断或替换，则从偏移 0 重新扫描。

## 7. 事件应用规则

### 7.1 通用流程

```text
读取事件行
  -> JSON 解析
  -> schema 校验
  -> scope × category 校验
  -> event_id 去重
  -> 派生 chain_key
  -> 事务内写入 events
  -> 对该链按 HLC 局部重放
  -> 更新 memory_items / memory_fts / memory_derivations
  -> 更新管理事件幂等键
  -> commit
```

非法事件不写入索引，整行进入 `quarantine/`，由 `doctor` 报告。

是否已应用只看 `events.event_id`，不使用 `last_applied_hlc` 过滤。离线晚到事件通过版本链局部重放处理，必须与全量重建结果一致。

链键规则：

- `memory.create`：`chain_key = event_id`；
- 其他单目标事件：`chain_key = target.version_root_id`；
- `memory.resolve`：多个父版本必须属于同一 `version_root_id`。

### 7.2 `memory.create`

- 校验 `scope × category`；非法组合返回 `INVALID_SCOPE_FOR_CATEGORY`，不写事件；
- `category=personality` 必须是 `scope=core`，不静默改写；
- 写 `core` 必须带 `user_confirmed=true` 和 `confirmation_message_id`，默认进入 `pending_review=1`；
- 同 scope 内已有相同 `canonical_key` 的 active 记忆时，返回 `DUPLICATE_KEY` 和已有 ID，不自动替代；
- `item_id = event_id`；
- `version_root_id = item_id`；
- `status=active`、`fidelity=full`、`conflict=0`、`is_preferred=1`；
- 计算 `occurred_ms`、`recorded_ms`、`valid_from_ms`、`valid_to_ms`、`sort_ms`；
- `chain_max_hlc = event.hlc`；
- 写入 FTS terms 和 derivations。

### 7.3 `memory.update`

- 用 `payload.target_id` 指向单个旧版本；
- 创建新 `memory_items` 行，`version_root_id` 继承旧链；
- `supersedes_id` 由 `target_id` 派生；
- 链内折叠时，被共同指向的旧版本变为 `superseded`；
- 所有分叉头保持 `status=active`、`conflict=1`，HLC 最大者为 `is_preferred=1`；
- 对已 `superseded` 版本的 update 视为分叉，不拒绝写入；
- 默认 `current` 只返回 `is_preferred=1` 的分叉头，并在结果里附带其他分叉头 ID；
- 如果目标不存在，事件进入 pending 队列，等待目标同步到达。

### 7.4 `memory.resolve`

- `payload.target_ids` 指向同一链的多个分叉头；
- 创建新的合并版本，`conflict=0`、`is_preferred=1`；
- 所有被列出的分叉头变为 `superseded`；
- `memory_history` 保留所有父版本和合并版本。

### 7.5 `memory.gistify`

- `payload.target_id` 指向目标记忆；
- `payload.gist_text` 必须存在，写入 `gist_text`；
- `fidelity` 从 `full` 降为 `summary` 或 `gist`；
- FTS 的 `terms` 改为 gist 的分词，不再索引原文；
- 所有 MCP 工具对 `fidelity != full` 只返回 `gist_text`；
- 原文保留在本地事件审计中，但 MCP 不可达；
- 人格卡不参与自动 gistify。

### 7.6 `memory.restore`

- 只由用户 CLI `steelhead restore <id>` 触发；
- `fidelity` 恢复为 `full`；
- 重新把原文分词写入 FTS；
- 这是用户主动提醒模型，不是模型自己回忆出来。

### 7.7 `memory.archive`

- 将目标行状态改为 `archived`，设置 `archived_at`；
- 从默认 FTS 检索中降权或排除；
- 不删除原始事件；
- `pinned=1`、`category=personality` 和高重要性记忆不自动归档；
- 管理事件写 `as_of` 和 `idempotency_key`；
- 自动整合只在 `leader_device` 运行。

### 7.8 `memory.forget`

- `payload.granularity=chain`（默认）时，整条 `version_root_id` 下所有版本变为 `deleted`；
- `granularity=version` 时只处理指定版本，需调用方显式传入；
- 所有 `derived_from` 含被删来源的派生记忆标记为 `stale`，默认不召回，并进入重新生成队列；
- 来源全部被删且无法重新生成的派生记忆一并 `deleted`；
- 写入 tombstone，触发 `profile.md` 和人格卡重新生成；
- 物理清理由 `memory.purge_request` / `memory.purge_ack` 完成，不直接改写其他设备文件。

purge 事件规则：

- `memory.purge_request` 必须引用 forget 事件并列出受影响 `event_id`；
- 各设备只改写自己文件中受影响事件的 `payload`，替换为存根；
- 改写完成后清理本机索引/日志/备份正文，并写 `memory.purge_ack`；
- 所有注册且未退役设备 ack 到齐后，状态变为 `purged`；
- 设备注册/退役由 `device.register` / `device.retire` 维护。

### 7.9 `memory.reinforce`

- `memory_session_end` 写一条 `memory.reinforce`；
- payload 包含本会话实际使用的 `item_id` 列表和 `as_of`；
- `recall_count` 和 `last_recalled_at` 由该事件派生；
- 不按每次 recall 写事件，避免日志膨胀。

### 7.10 `memory.reflect`

- 创建 `kind=reflection` 或 `kind=commitment` 的派生记忆；
- `payload.derived_from` 必填，缺失时拒绝写入；
- 写入 `memory_derivations`；
- 会话摘要的 `category=episodic`、`kind=reflection`、`tags` 含 `session_summary`，scope 为当前 profile 私有 scope；
- 反思本身也遵守分级遗忘和 `stale` 规则。

### 7.11 `diary.publish`

- 创建 `scope=diary`、`category=project`、`kind=diary` 的记忆；
- 由 work profile 写入本机事件文件；
- 必须通过 R17 脱敏、字段白名单和 `visibility` 检查；
- 聊天 profile 只读。

### 7.12 状态与版本链折叠

状态：

- `active`：当前有效；分叉头可带 `conflict=1`；
- `superseded`：已被替代；
- `archived`：自然衰减；
- `stale`：来源变化，待重新生成；
- `deleted`：用户明确遗忘；
- `purged`：正文已从受管副本清除。

折叠函数必须满足：

```text
给定同一链内的事件集合，按 HLC 排序后折叠，
输出与到达顺序无关的 memory_items 状态。
```

增量应用遇到 HLC 小于链内最大值的事件时，删除该链的物化行并按 HLC 重放整条链。全量重建和增量应用共用同一个折叠函数。

## 8. 多设备同步

### 8.1 文件布局

每个设备只写自己的文件：

```text
events/<device_id>/<YYYY-MM>.jsonl
```

设备 A 不得追加到设备 B 的文件。这样可以避免文件级写冲突。

### 8.2 本地写入流程

```text
acquire local events.lock
  -> update HLC
  -> increment device_seq
  -> append one JSON line
  -> flush + fsync
release lock
  -> apply event to SQLite
```

如果进程在 append 后、索引更新前崩溃，启动扫描会重新应用事件。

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
  -> 每条链按 HLC 局部重放
  -> 更新 event_files 游标
```

规则：

- 不以 `last_applied_hlc` 作为全局游标；
- 已应用判定只看 `events.event_id`；
- 新事件 HLC 大于该链当前 `chain_max_hlc` 时增量应用；
- 否则删除该链物化行，按 HLC 重放整条链；
- 跨链影响（派生级联）在链重放后，对受影响的派生记忆再执行一次标记；
- 增量结果必须与按 HLC 全量重建逐行相等。

如果两个不同内容的行使用同一个 `event_id`，视为数据完整性问题：不覆盖，写入 `quarantine/`，由 `doctor` 报告。

### 8.6 并发修改

同一链中出现多个 `memory.update` 指向同一 `target_id` 时：

- 被共同指向的旧版本为 `superseded`；
- 所有分叉头 `status=active`、`conflict=1`；
- HLC 最大的分叉头 `is_preferred=1`；
- `current` 和启动包只返回 preferred 头，并附带其他分叉 ID；
- `memory_history` 返回所有分叉；
- 用户执行 `memory.resolve(target_ids, text)` 合并，所有父分叉变为 `superseded`，新版本 `conflict=0`。

最终状态由链内事件集合决定，与同步到达顺序无关。

### 8.7 删除、purge 与设备确认

- `memory.forget` 默认作用于整条版本链，并级联标记派生记忆；
- `memory.forget` 只产生 tombstone，不直接删除其他设备文件；
- 用户执行 `steelhead purge <forget_event_id>` 后写 `memory.purge_request`；
- 每台注册设备把本机写过的受影响事件 `payload` 改写为脱敏存根，清理本机索引/日志/备份正文，再写 `memory.purge_ack`；
- 所有注册且未退役设备 ack 到齐后，状态变为 `purged`；
- 仍未 ack 的设备由 `doctor` 报告。

Steelhead 只保证在受管副本中清除正文。Git 历史、Syncthing `.stversions/` 和用户离线备份需要用户自行处理。

### 8.8 设备身份与 `device_seq`

- 新设备首次启动写 `device.register`；
- 停用设备写 `device.retire`，之后其文件只读，不再参与 purge 确认；
- `device_seq` 从本设备事件文件最后一条完整行恢复，不单独持久化；
- 恢复时默认生成新 `device_id`；
- 只有 `steelhead restore --reuse-device-id` 且用户确认旧设备已停用时才复用原 ID；
- 复用原 ID 时，`device_seq` 从该设备已有事件文件最大值 + 1 继续；
- 启动检查发现本设备文件中有本进程未写过的更大 `device_seq`，拒绝写入并报告。

### 8.9 整合 leader

自动整合只在一台设备运行：

```toml
[consolidation]
leader_device = "windows-desktop"
schedule = "daily"
```

非 leader 不运行自动整合。leader 退役后，`doctor` 提示重新指定。`memory.archive` 和 `memory.gistify` 使用幂等键，折叠时同键重复事件只取 HLC 最小的一条。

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
| 写入 `core` | 仅 personality / skill preference，需确认和 review | 同左，另需脱敏和 200 字限制 |
| 读取 `chat` | 是 | 否 |
| 写入 `chat` | 是 | 否 |
| 读取 `work` | 否 | 是 |
| 写入 `work` | 否 | 是 |
| 读取 `diary` | 是，只读 | 是 |
| 写入 `diary` | 否 | 是 |

写 `core` 必须带 `user_confirmed=true` 和 `confirmation_message_id`。新写入默认 `pending_review=1`，在 review 延迟内不进入启动包。

### 9.2 工具列表

所有读写工具携带 `session_id`：

```text
memory_session_start(profile, first_message?, budget_tokens?)
memory_remember(session_id, scope, category, kind, text, occurred_at?, valid_from?, time_precision?,
                tags?, importance?, emotional_salience?, pinned?, source?, canonical_key?,
                user_confirmed?, confirmation_message_id?)
memory_recall(session_id, query, scope?, category?, time_range?, mode?, include_archived?, limit?)
memory_timeline(session_id, from?, to?, scope?, category?, limit?)
memory_history(session_id, id)
memory_update(session_id, id, patch)
memory_resolve(session_id, target_ids, text, source)
memory_forget(session_id, id, granularity?, reason?)
memory_restore(session_id, id)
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
- `memory_purge` 只通过本地 CLI 执行；
- `memory_history` 返回完整版本链和分叉；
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

人格记忆规则：

- personality 必须先加载，预算先扣除；
- 人格卡上限 600 tokens；超限使用压缩人格卡；
- 人格卡不存在时加载证据并截断，返回 `personality_card_missing=true`；
- token 计数固定：中文按 1 字约 1 token，其他按 `len(text) / 4`。

维护模式：

- 只在 `--maintenance` 下暴露 `maintenance_next_task` / `maintenance_submit`；
- 客户端模型生成 gist、反思、人格卡，服务端校验长度、`derived_from` 和 scope；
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
- 需要降低分辨率时写 `memory.gistify`；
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
  -> R17 脱敏（值模式 + 结构模式）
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

R17 脱敏规则：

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

[session]
idle_timeout_minutes = 120
budget_tokens = 2500
personality_max_tokens = 600
max_items = 15
recent_episodic_days = 7
core_review_delay_hours = 24

[session.chat]
budget_tokens = 2500
recent_episodic_days = 7

[session.work]
budget_tokens = 2700
recent_episodic_days = 14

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
3. 从本设备事件文件最后一条完整行恢复 `device_seq`；
4. 检测本设备文件中是否存在未由本进程写入且更大的 `device_seq`；
5. 打开 SQLite，检查 schema 版本；
6. 扫描事件日志并校验 scope × category；
7. 对未应用事件执行版本链局部重放；
8. 检查 `fts_dict_hash`，必要时提示 FTS 重建；
9. 报告冲突、损坏文件、quarantine、purge 待确认和 `stale` 派生记忆。

### 15.2 崩溃安全

- JSONL 追加使用 `O_APPEND` 语义；
- 每行写完立即 flush 和 fsync；
- SQLite 使用 WAL；
- 写事务尽量短；
- 事件先落盘，再更新索引；
- 索引更新失败可在下次启动按链重放。

### 15.3 重建索引

```text
steelhead index rebuild
```

流程：

1. 获取写锁；
2. 创建临时 SQLite；
3. 读取全部事件；
4. 按 `chain_key` 分组，每条链按 HLC 排序并折叠；
5. 重建 `memory_items`、`memory_fts`、`memory_derivations`、`devices`、`purge_acks`；
6. 校验计数和链状态；
7. 原子替换旧索引。

增量应用与全量重建必须共用同一个折叠函数，结果逐行相等。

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
- 本设备 `device_seq` 异常。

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
- 版本链折叠：create / update / archive / forget / resolve；
- 乱序增量应用与全量重建结果逐行相等（性质测试）；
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
- gistify 后任何 MCP 返回不含 canary，FTS 搜不到原文；
- `steelhead show --raw` 能显示原文；
- forget 级联：历史版本、反思、`profile.md` 不含 canary；
- archive 后默认不可见，`include_archived=true` 只返回 gist；
- forget 后检索不可见，且不会被假遗忘路径绕过；
- work 写 core 的组合限制和 review 延迟；
- `diary_publish` 后 chat 只能读，不能写；
- 删除索引后重建结果一致。

### 16.3 多设备测试

1. 设备 A/B 离线写入并同步；
2. 乱序到达、时钟偏移、重复 event_id；
3. 同一 canonical_key 并发 create；
4. 同一 v1 并发 update，验证分叉、preferred 和 resolve；
5. forget 先于 create 到达；
6. archive 晚于 update 到达；
7. purge 两设备清除与 ack；
8. 只有 leader 产生整合事件；
9. 重复 device_id 写入被拒绝；
10. `superseded`、`archived`、`stale`、`deleted` 在两端一致。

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
- `conflict` / `is_preferred` 分叉状态和 `memory.resolve`；
- `memory_derivations`、`devices`、`purge_acks` 表；
- purge 设计、存根格式、设备注册；
- 非法事件 quarantine。

### Milestone 1：MCP 最小可用（P1）

- chat/work profile、`session_id` 和自动 bootstrap；
- personality 优先、profile 配方、600 token 人格卡；
- core 写入的确认与 review 延迟；
- `memory_history`、`memory.gistify`、`memory.archive`；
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
- R17 值模式/结构模式脱敏；
- `visibility` 检查和删除比例限制；
- chat/work 权限测试。

### Milestone 4：记忆质量与模型维护（P4）

- 客户端维护任务：梗概化、合并、反思、人格卡压缩；
- `maintenance_next_task` / `maintenance_submit`；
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
