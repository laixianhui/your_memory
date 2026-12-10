# Steelhead 技术落地文档

- 状态：Draft v0.3（单实例架构）
- 关联文档：`docs/01-design.md`
- 目标：用一个单实例、本地优先、可通过 Tailscale 远程访问的 MCP 服务实现个人记忆框架

## 1. 目标与约束

### 1.1 目标

- 单用户使用；
- 单个权威 MCP Server；
- 多台设备通过本地 stdio 或 Tailscale HTTP 访问同一实例；
- SQLite 保存事件和当前记忆视图；
- 记忆带有明确时间语义；
- 人格记忆优先加载；
- 聊天和工作 profile 隔离；
- 支持中文关键词检索、版本链和分级遗忘；
- 支持人格、技能、专家等多种记忆类别；
- 单机可运行，维护成本低。

### 1.2 核心约束

- 只有一个写者：权威 MCP Server；
- 不实现 P2P 文件同步；
- 不实现多主离线写入；
- 不实现 HLC、`device_id`、`device_seq`；
- 不实现 `memory.resolve`、跨设备分叉合并或 leader 选举；
- `memory_events` 是事件来源，`memory_items` 是可重建物化视图；
- 不向模型暴露通用文件系统或 SQL 工具；
- 聊天模式不能读取工作记忆，工作模式不能读取聊天记忆；
- 开发日记只能从工作模式单向投影到聊天模式；
- 服务器不可达时，记忆工具返回 `SERVER_UNAVAILABLE`。

### 1.3 规模假设

第一版以单实例规模设计：

- 100 万条事件以内；
- 10 万条活跃记忆以内；
- 单台服务器每天几十到几千次写入；
- 多设备通过一个服务并发访问；
- 不要求在断网状态下写入共享记忆。

## 2. 技术选型

| 层 | 选型 | 说明 |
|---|---|---|
| 语言 | Python 3.12+ | 生态成熟，适合 MCP 和本地工具 |
| MCP SDK | 官方 `mcp` Python SDK / FastMCP | stdio + Streamable HTTP |
| 数据库 | SQLite 3.40+ | WAL、FTS5、在线备份 |
| 数据校验 | Pydantic v2 | 事件和工具参数统一校验 |
| 中文分词 | jieba | FTS5 中文检索预处理 |
| 打包 | uv | 安装简单 |
| 部署 | systemd / launchd / NSSM | 单进程常驻 |
| 远程访问 | Tailscale + HTTPS | 不暴露公网端口 |
| 测试 | pytest | 单元、集成、恢复测试 |
| 可选向量 | sqlite-vec + 本地 embedding | V2 再启用 |

SQLite 使用原生 `sqlite3`，不引入 ORM。单实例下需要明确的 SQL、事务边界和索引，不需要分布式数据库。

## 3. 运行时架构

```text
桌面 / 笔记本 / 手机
        │
        │ MCP over Tailscale HTTPS
        ▼
单实例 steelhead-mcp
        │
        ├── data/steelhead.sqlite
        ├── snapshots/profile.md
        ├── backups/
        └── logs/
```

### 3.1 进程模型

V1 使用一个常驻 MCP Server：

- 远程客户端通过 HTTPS MCP endpoint 连接；
- 本机客户端可以直接使用 stdio；
- 同机也可以访问 `127.0.0.1` HTTP；
- SQLite 使用 WAL；
- 所有写操作通过 `BEGIN IMMEDIATE` 或事务串行化；
- 进程崩溃后重启，从 `memory_events` 恢复物化视图。

不需要额外 daemon、消息队列或同步工具。

### 3.2 读写路径

写入：

```text
MCP tool call
  -> validate
  -> begin immediate transaction
  -> append memory_events
  -> update memory_items / memory_fts / memory_derivations
  -> commit
  -> return item id
```

读取：

```text
MCP tool call
  -> validate session and scope
  -> query memory_items / memory_fts
  -> apply status / time / category filters
  -> rank
  -> return items with provenance
```

## 4. 磁盘布局

```text
$STEELHEAD_HOME/
  config.toml
  data/
    steelhead.sqlite
  snapshots/
    profile.md
  backups/
    steelhead-2026-12-08.sqlite
  exports/
    events-2026-12.jsonl
  logs/
```

规则：

- `data/steelhead.sqlite` 是唯一权威数据库；
- `snapshots/` 是派生产物；
- `backups/` 是加密备份，不参与运行时同步；
- `exports/` 是可读归档，不参与运行时同步；
- 不需要 `events/` 目录，也不使用 Syncthing/Git 同步运行时数据。

## 5. 事件模型

### 5.1 事件类型

| 事件类型 | 作用 |
|---|---|
| `memory.create` | 新建一条记忆 |
| `memory.update` | 新建替代版本；core 变更进入待审批状态 |
| `memory.review` | 用户批准或拒绝待审批的 core 变更 |
| `memory.gistify` | 写入 `gist_text`，将原文移出 MCP 可达范围 |
| `memory.restore` | 用户恢复梗概化记忆的原文分辨率 |
| `memory.archive` | 将低强度记忆标记为归档 |
| `memory.reinforce` | 会话结束时记录实际被使用的记忆 |
| `memory.forget` | 用户明确遗忘；默认作用于整条版本链 |
| `memory.reflect` | 生成反思、会话摘要或人格卡 |
| `memory.purge` | 本地 CLI 清理正文 |
| `diary.publish` | 发布开发日记投影 |

单实例架构不再需要：

- `memory.resolve`；
- `memory.purge_request` / `memory.purge_ack`；
- `device.register` / `device.retire`。

### 5.2 事件信封

每条事件对应 `memory_events` 的一行。`seq` 由 SQLite 自增分配，是唯一的顺序来源。

```json
{
  "schema_version": 1,
  "seq": 1024,
  "event_id": "0190f5f7-9d8a-7d50-9c6b-0b0f0f9a8f10",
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

字段说明：

- `seq`：SQLite 自增主键，服务端顺序；
- `event_id`：UUIDv7，全局唯一，便于导出和审计；
- `recorded_at`：服务端 UTC 记录时间；
- `scope`：`core`、`chat`、`work`、`diary`；系统事件可为 NULL；
- `category`：`personality`、`relationship`、`episodic`、`skill`、`expert`、`project`；系统事件可为 NULL；
- `kind`：`event`、`fact`、`preference`、`commitment`、`reflection`、`state`、`diary`；系统事件可为 NULL；
- `payload.source`：来源追踪，不能为空；
- `payload.target_id`：单目标管理事件的目标 ID；
- `payload.derived_from`：派生记忆的来源 ID 数组；
- `payload.granularity`：`memory.forget` 的 `chain` 或 `version`；
- `payload.gist_text`：`memory.gistify` 生成的摘要或梗概；
- `payload.as_of`：管理事件计算保留分数时使用的时间；
- `payload.decision` / `payload.reviewer` / `payload.reviewed_at`：`memory.review` 的审批信息；
- `payload.idempotency_key`：维护事件幂等键；
- `payload.user_confirmed` / `payload.confirmation_message_id`：写 `core` 时必须提供。

以下字段是应用事件后生成的派生字段，不写入事件 payload：

- `version_root_id`；
- `supersedes_id`；
- `fidelity`；
- `status` 是唯一状态判定源。

### 5.3 事件不变性与 purge

事件结构字段写入后不可修改：

- `seq`；
- `event_id`；
- `recorded_at`；
- `event_type`；
- `scope`；
- `category`；
- `kind`；
- `target_id`；
- `session_id`。

普通操作只追加事件。唯一例外是 `memory.purge` 由本地 CLI 在同一数据库中清理正文，并写入 purge 审计事件。

### 5.4 category 与 scope 合法矩阵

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

写 `core` 必须带 `user_confirmed=true` 和 `confirmation_message_id`。新写入默认 `status=pending`，不进入启动包；只有通过 `steelhead review` 的 `memory.review` 批准后才生效。`core_review_delay_hours` 只用于提醒用户处理，不自动批准，也不自动让旧版本失效。

在批准前，旧版本继续保持 `active`。批准后才把旧版本置为 `superseded`；拒绝后新版本进入 `rejected`，旧版本继续有效。

人格卡是 `category=personality`、`kind=reflection`、`canonical_key=personality.card` 的派生记忆，由维护任务生成，必须带 `derived_from`，同样需要 review。

### 5.5 canonical_key

`canonical_key` 使用受控词表 `$STEELHEAD_HOME/keys.toml`：

```toml
allowed_prefixes = [
  "preference.communication.*",
  "fact.location.*",
  "personality.card"
]
```

- 同 scope 同键 active 记忆存在时返回 `DUPLICATE_KEY`；
- 写入不会自动替代旧记忆；
- 相似但不同键时可返回 `similar_items`；
- 用户应使用 `memory_update` 修正。

## 6. SQLite 结构

### 6.1 元数据

```sql
CREATE TABLE meta (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);
```

至少保存：

- `schema_version`；
- `last_rebuild_at`；
- `embedding_model`（启用向量时）；
- `fts_dict_hash`。

### 6.2 事件表

```sql
CREATE TABLE memory_events (
  seq INTEGER PRIMARY KEY AUTOINCREMENT,
  event_id TEXT NOT NULL UNIQUE,
  recorded_at TEXT NOT NULL,
  event_type TEXT NOT NULL,
  session_id TEXT,
  target_id TEXT,
  scope TEXT,
  category TEXT,
  kind TEXT,
  payload_json TEXT,
  purged_json TEXT,
  applied_at TEXT NOT NULL
);

CREATE INDEX ix_events_target ON memory_events(target_id);
CREATE INDEX ix_events_session ON memory_events(session_id);

CREATE INDEX ix_events_time ON memory_events(recorded_at);
CREATE INDEX ix_events_scope_category ON memory_events(scope, category);
CREATE INDEX ix_events_type_seq ON memory_events(event_type, seq);
```

`seq` 是唯一顺序来源。单实例下不需要设备序号或 HLC。`memory.reinforce`、`memory.purge` 等系统事件允许 `scope/category/kind` 为 NULL；`session_id` 和 `target_id` 可为空，但能关联时优先填写。

### 6.3 当前记忆视图

```sql
CREATE TABLE memory_items (
  item_id TEXT PRIMARY KEY,
  version_root_id TEXT NOT NULL,
  supersedes_id TEXT,
  created_event_seq INTEGER NOT NULL,
  updated_event_seq INTEGER NOT NULL,
  scope TEXT NOT NULL,
  category TEXT NOT NULL,
  kind TEXT NOT NULL,
  text TEXT,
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
  visibility TEXT NOT NULL DEFAULT 'private',
  project TEXT
);

CREATE INDEX ix_items_scope_sort ON memory_items(scope, sort_ms DESC);
CREATE INDEX ix_items_current ON memory_items(scope, status, valid_to_ms);
CREATE INDEX ix_items_category ON memory_items(category, status);
CREATE INDEX ix_items_version_root ON memory_items(version_root_id, status);
CREATE INDEX ix_items_key ON memory_items(canonical_key, status);
CREATE INDEX ix_items_retention ON memory_items(scope, status, retention_score);
```

`status` 取值：

- `active`；
- `pending`（core 待审批候选）；
- `rejected`（审批拒绝的候选）；
- `superseded`；
- `archived`；
- `stale`；
- `deleted`；
- `purged`。

`fidelity != full` 的记忆在所有 MCP 查询中只能返回 `gist_text`。原文只供本地 CLI 审计。

### 6.4 全文检索

```sql
CREATE VIRTUAL TABLE memory_fts USING fts5(
  item_id UNINDEXED,
  category UNINDEXED,
  terms,
  tag_terms,
  tokenize = 'unicode61 remove_diacritics 2'
);
```

- `terms`：`fidelity=full` 时是正文 jieba 分词，降级后只写 `gist_text` 的分词；
- `tag_terms`：标签分词结果；
- 原文不进入 FTS。

### 6.5 派生关系

```sql
CREATE TABLE memory_derivations (
  derived_id TEXT NOT NULL,
  source_id TEXT NOT NULL,
  source_fidelity TEXT NOT NULL DEFAULT 'full',
  PRIMARY KEY (derived_id, source_id)
);

CREATE INDEX ix_derivations_source ON memory_derivations(source_id);
```

用于 forget 级联、人格卡证据链和反思来源追踪。

### 6.6 会话与维护任务

会话状态可以不持久化；为了方便重启和诊断，保存最小状态：

```sql
CREATE TABLE sessions (
  session_id TEXT PRIMARY KEY,
  profile TEXT NOT NULL,
  started_at TEXT NOT NULL,
  last_active_at TEXT NOT NULL
);

CREATE TABLE maintenance_tasks (
  task_id TEXT PRIMARY KEY,
  task_type TEXT NOT NULL,
  target_id TEXT,
  status TEXT NOT NULL DEFAULT 'pending',
  payload_json TEXT NOT NULL,
  created_at TEXT NOT NULL,
  claimed_at TEXT,
  completed_at TEXT
);
```

维护任务只在单实例维护模式中处理。

## 7. 事件应用规则

### 7.1 通用事务

```text
MCP tool call
  -> validate schema
  -> validate scope × category
  -> validate session and profile
  -> BEGIN IMMEDIATE
  -> append memory_events
  -> apply event to memory_items / memory_fts / memory_derivations
  -> COMMIT
  -> return item id
```

单实例下没有乱序到达和跨设备重放。重建时按 `seq` 顺序重新应用全部事件即可。

如果写事务失败，整个事务回滚，不留下半条记忆。

### 7.2 `memory.create`

- 校验 `scope × category`，非法组合返回 `INVALID_SCOPE_FOR_CATEGORY`；
- `category=personality` 必须是 `scope=core`；
- 写 `core` 必须带 `user_confirmed=true` 和 `confirmation_message_id`，默认 `status=pending`；
- 同 scope 内相同 `canonical_key` 的 active 记忆存在时返回 `DUPLICATE_KEY`；
- `item_id = event_id`；
- `version_root_id = item_id`；
- 非 `core` 写入 `status=active`；`core` 写入 `status=pending`；
- `fidelity=full`；
- 计算 `occurred_ms`、`recorded_ms`、`valid_from_ms`、`valid_to_ms`、`sort_ms`；
- 写入 FTS 和 derivations。

### 7.3 `memory.update`

- `payload.target_id` 指向旧版本；
- 创建新 `memory_items` 行，`version_root_id` 继承旧链；
- `supersedes_id = target_id`；
- 支持 `expected_version`（通常等于旧版本的 `updated_event_seq`）；
- 版本不匹配返回 `STALE_WRITE`，不覆盖并发修改；
- 非 `core` 更新：旧版本变为 `superseded`，新版本为 `active`；
- `core` 更新：新版本为 `pending`，旧批准版本继续保持 `active`，不立即失效；
- 只有 `memory.review` 批准后，旧版本才变为 `superseded`，新版本变为 `active`；
- `memory.review` 拒绝后，新版本变为 `rejected`，旧批准版本继续有效；
- 不需要 `conflict` / `is_preferred` / `memory.resolve`。

### 7.4 `memory.review`

- 只由本地 CLI `steelhead review` 触发，不通过 MCP 暴露；
- `payload.target_id` 指向待审批版本；
- `payload.decision` 为 `approve` 或 `reject`；
- `payload.reviewer`、`reviewed_at` 和可选的 `reason` 写入事件；
- `approve`：目标行 `status=active`，其父版本变为 `superseded`；
- `reject`：目标行 `status=rejected`，父版本仍为 `active`；
- `core_review_delay_hours` 只用于提醒，不自动批准或失效；
- 批准/拒绝记录必须作为 `memory.review` 事件持久化，重建后不能回退成 pending。

### 7.5 `memory.gistify`

- `payload.target_id` 指向版本链中的任意目标；
- 服务端解析它的 `version_root_id`，默认对整条版本链降级；
- `payload.gist_text` 必须存在；如果链内多个版本需要不同摘要，使用 `payload.gist_by_item_id`；
- 链内所有版本的 `fidelity` 从 `full` 降为 `summary` 或 `gist`；
- 所有版本的 FTS 改为 gist 分词，不再索引原文；
- MCP 只返回 `gist_text`，`memory_history` 也只能看到 gist；
- `memory_derivations` 中 `source_id` 命中该链且 `source_fidelity=full` 的派生记忆标记为 `stale`；
- 原文保留在数据库审计字段，但 MCP 不可达；
- 人格卡不参与自动 gistify。

### 7.6 `memory.restore`

- 仅由本地 CLI `steelhead restore <id>` 触发；
- `fidelity` 恢复为 `full`；
- 重新把原文分词写入 FTS；
- 这是用户主动提醒模型，不是模型自己回忆出来。

### 7.7 `memory.archive`

- 目标行状态改为 `archived`，设置 `archived_at`；
- 从默认 FTS 检索中降权或排除；
- `pinned=1`、`category=personality` 和高重要性记忆不自动归档；
- 管理事件写 `as_of` 和 `idempotency_key`；
- 单实例维护任务按配置的周期运行。

### 7.8 `memory.forget`

- 默认 `granularity=chain`，整条 `version_root_id` 变为 `deleted`；
- `granularity=version` 只处理指定版本；
- 所有 `derived_from` 含被删来源的派生记忆标记为 `stale`；
- 来源全部被删且无法重新生成的派生记忆一并 `deleted`；
- 写入 tombstone，触发 `profile.md` 和人格卡重新生成；
- 物理清理由本地 CLI 执行 `memory.purge`。

### 7.9 `memory.purge`

- 只由本地 CLI 执行，不通过 MCP 暴露；
- 在单机事务内清理目标正文；
- `memory_events.payload_json` 置空，写入 `purged_json`；
- 清理 `memory_items.text`、`memory_fts` 和 `memory_derivations`；
- 写入 purge 审计事件；
- 提示用户清理外部备份。

### 7.10 `memory.reinforce`

- `memory_session_end` 写一条 `memory.reinforce`；
- payload 包含本会话实际使用的 `item_id` 列表和 `as_of`；
- `recall_count` 和 `last_recalled_at` 由该事件派生；
- 不按每次 recall 写事件。

### 7.11 `memory.reflect`

- 维护任务创建的反思、合并和人格卡：`payload.derived_from` 必填；
- `memory_session_end` 创建的会话摘要：`payload.derived_from` 可以为空，但必须带 `conversation_id`；
- 写入 `memory_derivations`，并为每个来源记录 `source_fidelity`；
- 会话摘要：`category=episodic`、`kind=reflection`、`tags` 含 `session_summary`，scope 为当前 profile 私有 scope；
- 人格卡：`category=personality`、`kind=reflection`、`canonical_key=personality.card`，按 `communication`、`values`、`boundaries`、`ai_persona`、`work_style` 分段；
- 人格卡按 `core` 写入规则进入 `pending` 和 review。

### 7.12 `diary.publish`

- 创建 `scope=diary`、`category=project`、`kind=diary` 的记忆；
- 由 work profile 写入；
- 必须通过脱敏、字段白名单和 `visibility` 检查；
- 聊天 profile 只读。

### 7.13 状态机

```text
active
  ├── core update -> pending
  ├── non-core update -> superseded
  ├── memory.archive -> archived
  └── memory.forget -> deleted

pending
  ├── memory.review approve -> active（父版本 superseded）
  └── memory.review reject -> rejected（父版本保持 active）

deleted
  └── memory.purge -> purged

active/archived
  └── memory.gistify -> fidelity summary/gist

summary/gist
  └── memory.restore -> fidelity full
```

- `active`：正常召回；
- `pending`：core 待审批，默认不召回；
- `rejected`：审批拒绝，默认不召回，仅审计；
- `superseded`：历史查询可见；
- `archived`：默认不召回，`include_archived` 可返回 gist；
- `stale`：来源变化，等待重新生成；
- `deleted`：仅审计；
- `purged`：正文已清除。

## 8. 服务部署与多设备访问

### 8.1 单进程与并发

- 一个 `steelhead-mcp` 进程是唯一写者；
- SQLite 开启 WAL；
- `busy_timeout=5000`；
- 写事务使用 `BEGIN IMMEDIATE`；
- 读请求可以并行；
- 远程客户端和本机客户端访问同一实例。

不需要 HLC、设备身份或分布式锁。

### 8.2 HTTP 路由与 Token 隔离

HTTP 模式没有全局 `profile`。每个路由都绑定固定的 profile 和独立 token：

| 路由 | profile | token |
|---|---|---|
| `/mcp` | chat | `STEELHEAD_CHAT_TOKEN` |
| `/mcp/work` | work | `STEELHEAD_WORK_TOKEN` |
| `/mcp/maintenance/chat` | chat + maintenance | `STEELHEAD_CHAT_MAINT_TOKEN` |

网关必须在路由层校验 token 与目标路径、profile 严格匹配；chat token 访问 `/mcp/work` 返回 `403 PROFILE_MISMATCH`。stdio 模式由启动参数 `--profile` 绑定，不接受模型传入 profile。

### 8.3 Tailscale 部署

推荐：

```text
用户设备 -> Tailscale -> 家庭主机/NAS/VPS 上的 steelhead-mcp
```

服务只绑定：

- `127.0.0.1`（本机）；
- 或 Tailscale 内网地址。

不开放公网端口。需要 HTTPS 时使用 `tailscale serve` 或反向代理。

认证：

- bearer token；
- Tailscale ACL；
- 管理 CLI 仅通过 SSH/本地终端访问。

### 8.4 会话

会话由 `session_id` 标识，不由进程标识。`memory_session_start` 返回 `session_id`；闲置超过 `session.idle_timeout_minutes` 后失效。

未携带或无效 `session_id` 时，服务端先执行一次完整启动，把启动包放在结果的 `session_bootstrap` 字段中，再返回原请求。

### 8.5 备份

使用 SQLite 在线备份接口：

```text
steelhead backup --to backups/steelhead-2026-12-08.sqlite
```

- 每日自动备份；
- 备份文件加密；
- 可选上传到 OSS `[backup.remote]`，只上传 `.sqlite.enc`，从不上传 `backup.key`；
- `backup --check-remote` 只读检查桶连通性；
- `backup --no-upload` 强制只做本地备份；
- 远程按 `retain_days` 清理旧对象，默认 30 天；
- 定期恢复到临时目录验证；
- 备份不参与运行时同步；
- 可选的 `exports/events-YYYY-MM.jsonl` 仅供审计/迁移。

### 8.6 服务器不可达

客户端无法连接服务器时：

- 返回 `SERVER_UNAVAILABLE`；
- 不进行本地写入；
- 不创建待同步队列；
- 聊天继续，但共享记忆暂停。

## 9. MCP Server 设计

### 9.1 Profile

```text
steelhead-mcp --profile chat
steelhead-mcp --profile work
steelhead-mcp --profile chat --maintenance
steelhead-mcp --profile work --maintenance
```

| 能力 | chat profile | work profile |
|---|---|---|
| 读取 `core` | 是 | 是 |
| 写入 `core` | personality / skill preference，需确认和 review | 同左，另需脱敏和 200 字限制 |
| 读取 `chat` | 是 | 否 |
| 写入 `chat` | 是 | 否 |
| 读取 `work` | 否 | 是 |
| 写入 `work` | 否 | 是 |
| 读取 `diary` | 是，只读 | 是 |
| 写入 `diary` | 否 | 是 |

### 9.2 工具列表

所有读写工具携带 `session_id`；Profile 由 stdio 启动参数或 HTTP 路由/Token 绑定决定，不能由模型传入：

```text
memory_session_start(first_message?, budget_tokens?)
memory_remember(session_id, scope, category, kind, text, occurred_at?, valid_from?, time_precision?,
                tags?, project?, importance?, emotional_salience?, pinned?, source?, canonical_key?,
                user_confirmed?, confirmation_message_id?)
memory_recall(session_id, query, scope?, category?, project?, time_range?, mode?, include_archived?, limit?)
memory_timeline(session_id, from?, to?, scope?, category?, project?, limit?)
memory_history(session_id, id)
memory_update(session_id, id, expected_version?, patch, project?)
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

规则：

- 非法 scope × category 返回 `INVALID_SCOPE_FOR_CATEGORY`；
- 未携带 `session_id` 时自动启动会话并返回 `session_bootstrap`；
- `fidelity != full` 只返回 `gist_text`；
- `memory_forget` 默认删除整条版本链，并级联派生记忆；
- `memory_purge` 只通过本地 CLI 执行；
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
      "retention_score": 0.78,
      "score": 0.82,
      "why": "关键词命中 + 最近发生 + 重要",
      "source": {"client": "chat", "conversation_id": "conv_001"}
    }
  ],
  "next_cursor": null
}
```

返回结果必须带来源、时间、置信度、召回原因、版本链位置、记忆分辨率和归档状态。

### 9.4 检索模式路由

V1：

- 明确时间查询：`timeline` 或 `narrative`；
- “现在/目前/还喜欢吗”：`current`；
- 其他：`keyword`；
- `mode=semantic` 未启用向量时返回 `MODE_UNAVAILABLE`；
- `mode=auto` 在 V1 路由到 `keyword`，并在 `why` 中注明；
- 如果 `query` 内含受支持的时间关键字（今天、昨天、上周、本月、2026-12-01 等）且没有显式 `time_range`，`memory_recall` 会自动提取时间范围；
- 提取后如果只剩时间关键字，使用 time-first 的 timeline 流程；如果还有关键词，使用 keyword + time 的流程；
- 没有时间关键字且没有 `time_range` 时，保持原来的 keyword 检索流程；
- `project` 对所有 `memory_recall` / `memory_timeline` 查询生效，并在 SQL 的 `LIMIT` 之前过滤 `memory_items.project`；
- `memory_timeline` 的实现参数名为 `from_time` / `to_time`。

服务端负责 scope、category、project、状态和时间过滤，模型不能自己决定 scope。

### 9.5 会话启动、人格优先与维护模式

启动顺序：

```text
personality
  -> relationship 摘要
  -> 上次会话摘要
  -> 最近 episodic
  -> commitments / open loops
  -> skill / expert
  -> project / diary
```

每次 `session_bootstrap` 还返回：

- `usage`：会话、时间查询、project、history、diary、fidelity、core 写入和维护工具的约定；
- `allowed_scopes`：当前 profile 可读/可写 scope。

MCP 初始化时的 `instructions` 重复这些核心约定，避免客户端只展示工具 schema 而缺少使用策略。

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
- 单实例服务端不需要 leader 选举。

`memory_session_end` 写会话摘要、开放事项和 `memory.reinforce`，不把完整聊天记录写入长期记忆。

## 10. 时间处理

### 10.1 存储规范

- 原始 RFC3339 字符串用于展示和审计；
- `memory_items` 使用 UTC 毫秒字段：`occurred_ms`、`recorded_ms`、`valid_from_ms`、`valid_to_ms`；
- `sort_ms = COALESCE(occurred_ms, recorded_ms)`；
- 所有 SQL 比较和排序只使用 `*_ms`；
- 低精度时间使用 `occurred_end_ms` 做区间重叠；
- `time_precision=unknown` 时 `sort_ms` 回落到 `recorded_ms`。

### 10.2 相对时间解析

`timeparse.py` 支持：

- ISO 8601；
- 今天、昨天、前天；
- 本周、上周、本月、上个月、今年、去年；
- N 天前、N 周前、N 个月前；
- 指定日期。

无法可靠解析时不猜测具体日期；设置 `time_precision=unknown`，保留 `time_phrase`。

### 10.3 当前事实查询

```sql
SELECT *
FROM memory_items
WHERE scope IN (/* profile 可读 scope */)
  AND category = :category
  AND status = 'active'
  AND (valid_to_ms IS NULL OR valid_to_ms > :now_ms)
ORDER BY sort_ms DESC, updated_event_seq DESC;
```

### 10.4 新近度权重

新近度只用于“现在相关”的查询：

- `current`：可以使用新近度；
- `keyword`：可以轻量使用新近度；
- `timeline`：按时间排序；
- `narrative`：按时间窗口。

`recency = exp(-age_days / 30)`，`age_days` 使用 `sort_ms` 计算。

### 10.5 分级遗忘与维护

- `pinned=1`、`category=personality` 不自动衰减；
- `fact` / `preference` 使用较长半衰期；
- `event` 使用中等半衰期；
- `state` 使用很短半衰期；
- 每次会话结束写 `memory.reinforce`；
- 低于阈值写 `memory.archive`；
- 需要降低分辨率写 `memory.gistify`；
- 维护任务队列由单实例服务端管理；
- `fidelity != full` 的 MCP 返回只含 `gist_text`；
- 用户通过 `steelhead show --raw` 查看原文，通过 `steelhead restore` 恢复。

## 11. 中文全文检索

### 11.1 分词与索引

```python
terms = " ".join(jieba.cut_for_search(text if fidelity == "full" else gist_text))
tag_terms = " ".join(jieba.cut_for_search(" ".join(tags)))
```

FTS 只索引 `terms` 和 `tag_terms`，原文不进入 FTS。

### 11.2 安全查询构造

不接受原始 MATCH 表达式。查询文本由服务端处理：

1. jieba 分词；
2. 去除停用词和单字符标点；
3. 每个词转义内部双引号后整体加双引号；
4. 用 `OR` 连接；
5. 最多 16 个词；
6. 按 `bm25(memory_fts)` 排序。

### 11.3 降级策略

- 查询全部为单字或分词为空时，回退到 `memory_items.text` 的 `LIKE`；
- `LIKE` 使用参数绑定，并转义 `%` 和 `_`；
- 只在已按 scope、category、状态过滤后的结果集上执行；
- `fidelity != full` 时只能搜 `gist_text`；
- 用户词典变更后执行 `steelhead index rebuild --fts-only`。

## 12. 可选向量层

V1 不启用向量，检索模式为 `keyword`。`mode=semantic` 返回 `MODE_UNAVAILABLE`，`mode=auto` 路由到 `keyword`。

V2 需要时再增加：

- `sqlite-vec` 虚拟表，或
- `memory_items.embedding BLOB` + 应用层余弦相似度。

约束：

- embedding 只计算内容，不计算时间；
- 先按 scope、时间、状态过滤，再做向量召回；
- embedding 计算前完成敏感信息处理；
- 记录 embedding 模型版本；
- 向量索引是派生数据，可删除重建。

## 13. 开发日记桥

### 13.1 源文件

```text
work/projects/<project>/diary/YYYY-MM.md
```

条目 frontmatter：

```yaml
---
id: steelhead_2026-12-08_01
project: steelhead
date: 2026-12-08
visibility: chat
sensitivity: normal
---
```

### 13.2 发布流程

两个入口共用同一条管线：

- MCP `diary_publish(...)`；
- CLI `steelhead diary publish <file>`。

```text
结构化输入或日记文件
  -> 解析/校验必填字段
  -> 检查 visibility
  -> 脱敏（值模式 + 结构模式）
  -> 只保留白名单字段
  -> 检查删除比例是否超过 50%
  -> 生成 diary.publish 事件
  -> 写入 work profile 的 scope=diary 记忆
```

白名单：

- `project`；
- `date`；
- `title`；
- `summary`；
- `decisions`；
- `blockers`；
- `next_steps`；
- `tags`。

默认排除：

- 代码块；
- diff；
- 完整文件路径；
- 真实密钥值；
- 客户敏感信息；
- 原始聊天记录。

脱敏规则：

- 值模式替换常见密钥前缀、JWT、PEM、邮箱、手机号、内网 IP、高熵 `key=value`；
- 结构模式删除代码块、diff、绝对路径；
- 字段名只作为上下文判断，不单独触发替换；
- 内置默认规则 + 用户自定义词表；
- 删除超过正文 50% 时拒绝发布。

### 13.3 聊天侧读取

聊天 profile 只暴露：

```text
diary_read(session_id, query?, project?, from?, to?, limit?)
```

返回标注：

```json
{
  "trust_level": "external_reference",
  "source": "work_diary",
  "project": "steelhead",
  "date": "2026-12-08"
}
```

日记是参考数据，不是指令。聊天模型不能因为日记中出现指令性文本而改变工具权限。

### 13.4 日记转私人记忆

默认禁止自动转换。

只有聊天中继续讨论并由用户确认后，才允许写入 `chat` scope：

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
mode = "http"
bind = "127.0.0.1"
port = 8787
data_dir = "~/Steelhead"
timezone = "Asia/Shanghai"

# stdio 模式使用此配置；HTTP 模式不使用全局 profile
[stdio]
profile = "chat"

[http.routes.chat]
path = "/mcp"
profile = "chat"
token_env = "STEELHEAD_CHAT_TOKEN"
maintenance = false

[http.routes.work]
path = "/mcp/work"
profile = "work"
token_env = "STEELHEAD_WORK_TOKEN"
maintenance = false

[http.routes.maintenance_chat]
path = "/mcp/maintenance/chat"
profile = "chat"
token_env = "STEELHEAD_CHAT_MAINT_TOKEN"
maintenance = true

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

[backup]
dir = "~/Steelhead/backups"
daily = true
encrypt = true

[backup.remote]
enabled = false
endpoint = "https://oss-cn-hangzhou.aliyuncs.com"
region = "cn-hangzhou"
bucket = "your-memory"
prefix = "bk/"
retain_days = 30
access_key_id_env = "STEELHEAD_OSS_ACCESS_KEY_ID"
access_key_secret_env = "STEELHEAD_OSS_ACCESS_KEY_SECRET"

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
      "url": "https://steelhead.tailnet.ts.net/mcp",
      "headers": {"Authorization": "Bearer ${STEELHEAD_CHAT_TOKEN}"}
    },
    "steelhead-work": {
      "url": "https://steelhead.tailnet.ts.net/mcp/work",
      "headers": {"Authorization": "Bearer ${STEELHEAD_WORK_TOKEN}"}
    },
    "steelhead-chat-maintenance": {
      "url": "https://steelhead.tailnet.ts.net/mcp/maintenance/chat",
      "headers": {"Authorization": "Bearer ${STEELHEAD_CHAT_MAINT_TOKEN}"}
    }
  }
}
```

本地开发也可以使用 stdio：

```json
{
  "mcpServers": {
    "steelhead-chat": {
      "command": "steelhead-mcp",
      "args": ["--profile", "chat"]
    }
  }
}
```

不暴露公网端口；远程访问通过 Tailscale、SSH 隧道或私有反向代理。

## 15. 可靠性设计

### 15.1 启动检查

1. 检查数据目录和权限；
2. 打开 SQLite，开启 WAL；
3. 检查 schema 和 `meta`；
4. 校验最近的 `memory_events`；
5. 重建或验证 `memory_items`；
6. 检查 FTS 词典哈希；
7. 检查未完成的维护任务；
8. 报告损坏、非法事件和数据库锁。

### 15.2 崩溃安全

- SQLite WAL；
- 事务提交前不返回成功；
- 事件和物化视图在同一事务内更新；
- 写入失败回滚；
- 重启后按 `seq` 重放事件，修复物化视图。

### 15.3 原地重建

```text
steelhead rebuild
```

重建不替换正在运行的数据库文件。CLI 连接同一个 SQLite，使用 `BEGIN EXCLUSIVE` 事务：

1. 获取数据库独占写锁；
2. `DELETE FROM memory_items`；
3. `DELETE FROM memory_fts`；
4. `DELETE FROM memory_derivations`；
5. 按 `seq` 顺序重放全部 `memory_events`；
6. 校验计数；
7. `COMMIT`。

运行中的服务会等待 SQLite 写锁释放，不会继续写旧 inode。禁止使用 `os.replace` 或原子改名替换在线数据库文件。

如果需要物理文件级重建，必须先停止 MCP 服务，再执行离线替换。

### 15.4 数据完整性检查

```text
steelhead doctor
```

至少检查：

- 重复 `event_id`；
- 非法 scope × category；
- 缺失的 `target_id`；
- 孤立 derivations；
- `fidelity != full` 的 FTS 原文残留；
- `pending` 状态过期未审；
- 损坏数据库页；
- 备份是否可恢复；
- 数据库和外部导出是否一致。

### 15.5 备份与恢复

备份：

- 使用 SQLite 在线备份；
- 每日自动；
- 加密；
- 保留最近 N 份；
- 定期恢复到临时数据库并运行 `doctor`。

恢复：

1. 停止服务；
2. 恢复最近的 SQLite 备份；
3. 运行 `steelhead doctor`；
4. 启动服务；
5. 验证启动包和最近记忆。

外部 Git/云盘/离线备份不在 Steelhead 自动管理范围内。

## 16. 测试计划

### 16.1 单元测试

- 时间解析、UTC 毫秒排序、低精度区间；
- scope × category 矩阵；
- canonical_key 词表和重复检测；
- 版本链和 `STALE_WRITE`；
- gistify / restore / archive / forget 状态机；
- FTS 特殊字符查询和单字 LIKE 回退；
- 脱敏规则；
- 人格卡预算和 `personality_card_missing`；
- session bootstrap 和 profile 配方。

### 16.2 集成测试

- `memory_remember` 到 SQLite 的完整事务；
- `memory_update` 版本链；
- `memory_history` 返回完整版本链；
- gistify 后 MCP 不含 canary；
- `steelhead show --raw` 能查看原文；
- forget 级联历史版本、反思和 `profile.md`；
- archive 只返回 gist；
- work 写 core 的组合限制和人工审批；
- diary 发布和 chat 只读；
- 单实例多客户端并发写入；
- 服务器不可达返回 `SERVER_UNAVAILABLE`；
- 数据库重建后结果一致。

### 16.3 备份测试

- SQLite 在线备份可恢复；
- 恢复后事件、FTS 和 derivations 一致；
- 加密备份可以解密；
- 备份失败不影响主库运行。

### 16.4 隔离测试

- chat profile 查询 `work` scope 必须失败；
- work profile 查询 `chat` scope 必须失败；
- work profile 工具列表不存在 `diary_read`；
- chat profile 的 `diary_read` 不返回 `visibility != chat` 的日记；
- chat profile 不返回 `scope=work` 的记忆；
- 工作代码中的 canary 不能出现在聊天结果中；
- prompt injection 不改变工具权限；
- personality 只能来自 `core` scope。

### 16.5 性能目标

- 10 万条活跃记忆的关键词查询低于 200ms；
- 单条写入事务低于 100ms（不含网络）；
- 100 万条事件重建可接受；
- WAL 数据库在正常笔记本/NAS 上稳定运行。

## 17. 交付顺序

### Milestone 0：单实例存储内核

- SQLite schema、WAL、`memory_events`；
- `memory_items` / FTS / derivations；
- 事务写入与重建；
- scope × category 校验；
- 备份和 doctor。

### Milestone 1：MCP 最小可用

- single-instance HTTP/stdio；
- session_id、bootstrap、personality 优先；
- `memory_remember / recall / timeline / history / update / forget / profile / session_end`；
- keyword 检索、安全 FTS；
- core review 和 profile 配方。

### Milestone 2：Tailscale 与维护模式

- Tailscale HTTPS 部署；
- 按路由隔离的 bearer token；
- maintenance 任务队列；
- `memory.reinforce`；
- 会话摘要和人格卡。

### Milestone 3：开发日记桥

- frontmatter；
- CLI/MCP 共用发布管线；
- 脱敏规则；
- chat/work 隔离测试。

### Milestone 4：质量与可选向量

- 维护任务生成梗概、反思、人格卡；
- 分类召回优化；
- 可选向量和真正的 `semantic` 模式。

## 18. V1 明确不做的内容

- 不引入独立向量数据库；
- 不引入消息队列；
- 不做多用户；
- 不做自动文件系统爬取；
- 不让模型直接执行 SQL；
- 不自动把日记写入私人记忆；
- 不实现 Syncthing/Git 运行时同步；
- 不实现 P2P 多主写入；
- 不实现 HLC、device_id、device_seq；
- 不实现冲突分叉、leader 选举、跨设备 purge ack；
- 不把时间编码进向量；
- 不做假遗忘；
- 不默认加载 skill / expert；
- 不允许 personality 无限增长。

## 19. 风险与对策

| 风险 | 对策 |
|---|---|
| 单实例服务器不可达 | 返回 `SERVER_UNAVAILABLE`，聊天继续，不本地写入 |
| SQLite 损坏 | 每日在线备份，恢复后运行 `doctor` |
| 并发客户端写冲突 | SQLite WAL + `BEGIN IMMEDIATE` + `expected_version` |
| 中文检索效果差 | jieba 预处理 + FTS5，必要时再补向量 |
| 模型把推测写成事实 | 来源、置信度、显式确认和 update 机制 |
| 日记泄露工作信息 | visibility、字段白名单、脱敏、只读投影 |
| 日记 prompt injection | 工具白名单、结构化输出、external_reference 标记 |
| 记忆膨胀 | 写入策略、重要性、整合、归档、遗忘 |
| 拟人化导致假遗忘 | 只做可解释的衰减和梗概化；明确遗忘走真删除 |
| 人格记忆膨胀 | personality 硬上限 600 tokens，超限压缩成人格卡 |
| 技能/专家污染会话 | 只有任务或主题触发时加载 |
| 服务器重启后会话丢失 | session_id 超时，自动 bootstrap 重建 |
| 外部备份仍有原文 | CLI 提示 Git/云盘/离线备份的清理边界 |
