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

V1 只使用少量事件类型：

| 事件类型 | 作用 |
|---|---|
| `memory.create` | 新建一条记忆 |
| `memory.update` | 新建替代版本，标记旧版本失效，并建立版本链 |
| `memory.gistify` | 将细节压缩为摘要或梗概，降低默认召回分辨率 |
| `memory.archive` | 将低强度记忆标记为归档，不删除原始事件 |
| `memory.forget` | 用户明确遗忘，标记删除并产生 tombstone |
| `memory.reflect` | 生成一条反思 |
| `diary.publish` | 发布一条开发日记投影 |

### 5.2 事件信封

每条事件是一行 UTF-8 JSON：

```json
{
  "schema_version": 1,
  "event_id": "0190f5f7-9d8a-7d50-9c6b-0b0f0f9a8f10",
  "device_id": "windows-desktop",
  "device_seq": 17,
  "hlc": "2026-12-08T14:22:31.123Z-c0007-windows-desktop",
  "recorded_at": "2026-12-08T14:22:31.123Z",
  "event_type": "memory.create",
  "scope": "chat",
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
    },
    "supersedes_id": null
  }
}
```

字段说明：

- `event_id`：UUIDv7，按时间大致有序，全局唯一；
- `device_id`：设备唯一标识；
- `device_seq`：该设备单调递增序号；
- `hlc`：混合逻辑时钟，用于多设备确定性排序；
- `recorded_at`：本机记录时间，UTC；
- `scope`：`core`、`chat`、`work`、`diary`；
- `category`：`personality`、`relationship`、`episodic`、`skill`、`expert`、`project`；
- `kind`：`event`、`fact`、`preference`、`commitment`、`reflection`、`state`、`diary`；
- `payload`：具体内容；
- `payload.canonical_key`：用于当前事实去重和冲突检测，可选；
- `payload.target_id`：`memory.update` / `memory.gistify` / `memory.archive` / `memory.forget` 的目标记忆 ID；
- `payload.supersedes_id`：更新时显式指定被替代的记忆 ID，可选；
- `source`：来源追踪，不能为空；
- `version_root_id`：应用后生成，用于聚合同一条事实或事件的所有版本；
- `fidelity`：应用后生成，表示 `full`、`summary` 或 `gist`。

### 5.3 事件不可变

事件写入后不能修改或删除。

- 修改记忆 = 写入 `memory.update`；
- 自然遗忘 = 写入 `memory.gistify` 或 `memory.archive`；
- 明确遗忘 = 写入 `memory.forget`；
- 反思摘要 = 写入 `memory.reflect`；
- 开发日记 = 写入 `diary.publish`。

`superseded` 表示历史版本，`archived` 表示自然衰减，`deleted` 表示用户明确要求遗忘。三者不能混用。

如果需要物理清理，必须通过单独的压缩/清理流程，并明确其跨设备影响。

### 5.4 `category` 定义

`category` 是必填字段，表达记忆的性质和加载策略：

| category | 含义 | 新会话默认加载 |
|---|---|---|
| `personality` | 用户长期人格、价值观、沟通偏好、边界；AI 稳定人格 | **必须最先加载** |
| `relationship` | 关系状态、共同经历、信任、敏感话题 | 加载小型摘要 |
| `episodic` | 发生过的具体事件和时间线 | 加载最近 7 到 14 天 |
| `skill` | 如何完成任务、流程、工具使用、用户偏好工作方法 | 任务触发后加载 |
| `expert` | 领域知识、事实、判断依据、参考材料 | 主题触发后加载 |
| `project` | 项目状态、任务、决策、代码相关记忆 | 项目触发后加载 |

约束：

- `category=personality` 的记忆必须位于 `core` scope；
- `category=personality` 默认 `pinned=1`；
- 人格记忆必须有硬 token 上限，建议不超过 600 tokens；
- 人格记忆超过上限时必须压缩成结构化人格卡，不能无限追加；
- 人格记忆不参与自动 `memory.gistify` 或 `memory.archive`，只能通过显式人格卡更新处理；
- `skill` 和 `expert` 不进入新会话默认上下文；
- `project` 记忆属于 `work` scope，聊天模式只能通过 `diary` 投影读取；
- `category` 不替代 `scope`：`scope` 管访问权限，`category` 管语义和加载策略。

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
- `last_applied_hlc`
- `last_rebuild_at`
- `embedding_model`（启用向量时）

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
  payload_json TEXT NOT NULL,
  applied_at TEXT NOT NULL
);

CREATE UNIQUE INDEX ux_events_device_seq
  ON events(device_id, device_seq);

CREATE INDEX ix_events_scope_time
  ON events(scope, recorded_at);

CREATE INDEX ix_events_category
  ON events(category, recorded_at);
```

`events` 表是事件日志的本地应用副本，便于审计和重建。JSONL 仍是事实来源。

### 6.3 当前记忆视图

```sql
CREATE TABLE memory_items (
  item_id TEXT PRIMARY KEY,
  version_root_id TEXT NOT NULL,
  scope TEXT NOT NULL,
  category TEXT NOT NULL,
  kind TEXT NOT NULL,
  text TEXT NOT NULL,
  occurred_at TEXT,
  recorded_at TEXT NOT NULL,
  valid_from TEXT,
  valid_to TEXT,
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
  gist_text TEXT,
  retention_score REAL NOT NULL DEFAULT 1.0,
  archived_at TEXT,
  last_recalled_at TEXT,
  recall_count INTEGER NOT NULL DEFAULT 0,
  supersedes_id TEXT,
  created_event_id TEXT NOT NULL,
  updated_event_id TEXT NOT NULL,
  hlc TEXT NOT NULL
);

CREATE INDEX ix_items_scope_time
  ON memory_items(scope, COALESCE(occurred_at, recorded_at));

CREATE INDEX ix_items_current
  ON memory_items(scope, status, valid_to);

CREATE INDEX ix_items_category
  ON memory_items(category, status);

CREATE INDEX ix_items_version_root
  ON memory_items(version_root_id, status);

CREATE INDEX ix_items_retention
  ON memory_items(scope, status, retention_score);

CREATE INDEX ix_items_key
  ON memory_items(canonical_key, status);
```

`status` 取值：

- `active`
- `superseded`
- `archived`
- `deleted`
- `purged`
- `conflicted`

`superseded` 只是历史版本，不代表遗忘；`archived` 是自然衰减后的低分辨率状态；`deleted` 才表示用户明确要求遗忘。
`last_recalled_at` 和 `recall_count` 是本机召回统计，用于调节衰减，不要求跨设备一致，也不写入主事件日志。

### 6.4 全文检索

```sql
CREATE VIRTUAL TABLE memory_fts USING fts5(
  item_id UNINDEXED,
  category,
  text,
  gist_text,
  search_terms,
  tags,
  tokenize = 'unicode61'
);
```

`search_terms` 是 jieba 预处理后的空格分隔词串。`text` 和 `gist_text` 都进入索引；默认召回优先返回 `gist_text`，历史查询再回到原文。写入、梗概化和重建索引时由程序生成，不由用户直接填写。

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

### 6.6 同步游标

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
  -> event_id 去重
  -> 按 HLC 排序
  -> 检查依赖（target_id）
  -> 事务内写入 events
  -> 更新 memory_items
  -> 更新 FTS
  -> 更新 meta.last_applied_hlc
  -> commit
```

所有操作必须幂等。重复应用同一 `event_id` 不应产生新结果。

### 7.2 `memory.create`

- 创建新的 `memory_items` 行；
- `item_id = event_id`；
- `version_root_id = item_id`；
- `category` 必须合法且与 event envelope 一致；
- `category=personality` 时强制写入 `scope=core` 且 `pinned=1`；
- 状态为 `active`；
- `fidelity` 初始为 `full`；
- 初始化 `retention_score`、`importance`、`emotional_salience`；
- 写入 FTS。

### 7.3 `memory.update`

- 创建新的 `memory_items` 行；
- 新行的 `version_root_id` 继承旧版本的根 ID；
- 新行继承旧版本的 `scope`、`category` 和 `kind`；
- 新行的 `supersedes_id` 指向旧 ID；
- 旧行状态改为 `superseded`；
- 如果新版本没有提供 `valid_from`，默认使用事件的 `recorded_at`；
- 如果旧版本没有 `valid_to`，将其设置为新版本 `valid_from`；
- 默认查询只返回 `active` 版本；
- 历史查询通过 `version_root_id` 或 `supersedes_id` 读取完整版本链；
- 如果旧 ID 不存在，事件进入 pending 队列，等待目标事件同步到达。

版本链不是遗忘。旧版本仍然存在，只是不再作为当前事实生效。

### 7.4 `memory.gistify`

- 目标行必须是 `active`、`superseded` 或 `archived`；
- `category=personality` 不能被自动 gistify，只能通过显式人格卡压缩流程处理；
- 写入或更新 `gist_text`；
- 将 `fidelity` 从 `full` 降为 `summary` 或 `gist`；
- 原始事件和原始正文继续保留在事件日志中；
- 默认检索优先返回 `gist_text`，只有历史查询或明确要求详情时才读取原文；
- 同步更新 FTS 中的 `gist_text`，保证梗概可以参与召回；
- 不改变版本链，不创建新的事实版本。

### 7.5 `memory.archive`

- 将目标行状态改为 `archived`；
- 设置 `archived_at`；
- 从默认 FTS 检索中降权或排除；
- 不删除原始事件；
- 档案仍可通过历史查询或明确恢复操作访问；
- `pinned=1` 或高重要性记忆默认不自动归档；
- `category=personality` 永远不自动归档。

### 7.6 `memory.forget`

- 目标行状态改为 `deleted`；
- 从当前视图、全文索引和向量索引中移除；
- 保留事件记录和 tombstone；
- 查询默认排除 `deleted`；
- 所有设备同步到 tombstone 后，才允许物理清理；
- 物理清理后的状态为 `purged`。

`memory.forget` 是用户的明确删除请求，不是普通的版本替代，也不是自然遗忘。

### 7.7 `memory.reflect`

- 创建 `kind=reflection` 的新记忆；
- 必须记录来源记忆 ID 列表；
- 不自动替代原始记忆；
- 反思本身也应遵守分级遗忘规则。

### 7.8 `diary.publish`

- 创建 `scope=diary` 的记忆；
- `kind=diary`；
- 由工作 profile 写入；
- 聊天 profile 只读。

### 7.9 版本链与分级遗忘规则

#### 版本链

```text
memory.create(v1)
  -> status=active, version_root_id=v1

memory.update(v2, target=v1)
  -> v1.status=superseded
  -> v2.status=active, version_root_id=v1, supersedes_id=v1
```

默认检索：

- `current` 只使用 `active`；
- `timeline` 可以使用所有版本；
- `semantic` 默认不返回 `superseded`；
- 用户明确要求“以前”或“变化过程”时，才展开版本链。

#### 分级遗忘

推荐状态机：

```text
active
  ├── 新版本出现 -> superseded
  ├── 自然衰减 -> archived
  └── 用户明确遗忘 -> deleted

deleted
  └── 全设备同步并确认 -> purged
```

默认策略：

- `active`：正常召回；
- `superseded`：历史查询可见，默认上下文不可见；
- `archived`：低权重或默认不召回，只能通过历史/明确检索访问；
- `deleted`：默认不可见，仅审计可见；
- `purged`：物理清理，不可恢复。

`fidelity` 的演进：

```text
full -> summary -> gist
```

- `full`：保留完整正文；
- `summary`：保留事件摘要；
- `gist`：只保留模糊梗概。

调整衰减时应满足：

- 高重要性衰减慢；
- 情绪强度高的记忆衰减慢；
- 被反复召回的记忆权重上升；
- `pinned=1` 不自动归档；
- 事实和偏好使用更长半衰期；
- 事件和短期状态使用较短半衰期；
- 衰减规则必须可解释、可配置、可重建，不使用随机失忆。

禁止假遗忘：

- 不允许数据仍在默认检索中，却对用户声称“完全不记得”；
- 如果只剩摘要或梗概，应明确说“我只记得大概”；
- 如果用户要求精确回忆，应通过历史查询或明确检索获取，而不是编造；
- 如果用户要求遗忘，应执行 `memory.forget`，而不是在提示词里假装忘记。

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

### 8.5 合并流程

```text
扫描所有 events/**/*.jsonl
  -> 只应用以换行结尾的完整行
  -> 逐行解析
  -> event_id 去重
  -> 收集未应用事件
  -> 按 HLC 排序
  -> 依赖满足后应用
  -> 更新 event_files 游标
```

如果两个不同内容的行使用同一个 `event_id`，视为数据完整性问题：

- 不覆盖；
- 写入 quarantine；
- 在 `steelhead doctor` 中报告；
- 阻止静默合并。

### 8.6 并发修改

同一记忆在两个设备上被修改时：

- 两个更新都保留；
- 两者都指向同一个旧 ID；
- 标记为 `conflicted`；
- `current` 查询默认返回最新 HLC 版本，同时附带冲突提示；
- 用户可以通过管理工具选择保留版本或生成新的合并版本。

单用户场景下冲突不常见，但不能静默丢失数据。

### 8.7 删除与同步

只有用户明确要求遗忘时才写入 tombstone。

- `superseded` 和 `archived` 都会保留原始事件，不需要 tombstone；
- 所有设备同步到 tombstone 后，检索立即排除该记忆；
- 物理清理必须显式执行；
- 清理前提示：这是不可逆操作，会影响所有同步设备；
- 清理完成后状态为 `purged`，原事件从所有同步副本中移除；
- 不允许用假遗忘代替 `memory.forget`。
## 9. MCP Server 设计

### 9.1 Profile

同一可执行文件支持两个 profile：

```text
steelhead-mcp --profile chat
steelhead-mcp --profile work
```

Profile 决定工具白名单，不依赖模型自觉遵守。

| 能力 | chat profile | work profile |
|---|---|---|
| 读取 `core` | 是 | 是 |
| 写入 `core` | 受控 | 受控 |
| 读取 `chat` | 是 | 否 |
| 写入 `chat` | 是 | 否 |
| 读取 `work` | 否 | 是 |
| 写入 `work` | 否 | 是 |
| 读取 `diary` | 是，只读 | 是 |
| 写入 `diary` | 否 | 是 |

### 9.2 工具列表

V1 保留最小工具集：

```text
memory_session_start(profile, first_message?, budget_tokens?)
memory_remember(scope, category, kind, text, occurred_at?, valid_from?, time_precision?, tags?, importance?, emotional_salience?, pinned?, source?)
memory_recall(query, scope?, category?, time_range?, mode?, include_archived?, limit?)
memory_timeline(from?, to?, scope?, category?, limit?)
memory_history(id)
memory_update(id, patch)
memory_forget(id, reason?)
memory_profile()
diary_read(query?, project?, from?, to?, limit?)
diary_publish(project, date, title, summary, decisions?, blockers?, next_steps?)
memory_session_end(summary?, open_loops?)
```

说明：

- `scope` 仍由 profile 做权限校验；
- `memory_session_start` 必须先加载 `category=personality`，再加载其他类别；
- 没有完成 `memory_session_start` 时，`memory_recall` 必须自动启动会话或返回 `SESSION_NOT_STARTED`；
- `memory_remember` 和 `memory_recall` 都必须显式处理 `category`；
- `diary_read` 只存在 chat profile；
- `diary_publish` 只存在 work profile；
- `memory_history` 返回同一 `version_root_id` 下的完整版本链；
- `memory_recall` 默认不返回 `archived`，`include_archived=true` 时才进入低权重候选；
- `memory_forget` 只用于用户明确遗忘，不允许被普通更新调用；
- `memory_profile` 返回压缩后的 personality card 和关系摘要，不返回全量人格条目；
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
      "time_precision": "day",
      "confidence": 0.9,
      "importance": 0.7,
      "version_root_id": "0190...",
      "supersedes_id": null,
      "fidelity": "full",
      "retention_score": 0.78,
      "score": 0.82,
      "why": "内容相似 + 最近发生 + 重要",
      "source": {
        "client": "chat",
        "conversation_id": "conv_001"
      },
      "archived": false,
      "conflict": false
    }
  ],
  "next_cursor": null
}
```

返回结果必须带有：

- 来源；
- 时间；
- 置信度；
- 召回原因；
- 是否冲突；
- 版本链位置；
- 记忆分辨率；
- 是否已归档。

### 9.4 `recall` 模式路由

`mode=auto` 时使用简单规则：

- 如果是明确时间查询：走 `timeline` 或 `narrative`；
- 如果包含“现在”“目前”“还喜欢吗”：走 `current`；
- 其他情况：走 `semantic`，并可选时间过滤。

不要让模型自己决定 scope，scope 由 profile 和服务端权限决定。

### 9.5 `memory_session_start` 与人格优先加载

新会话的第一次记忆读取必须由服务端确定性组装，不能让模型自己决定先加载什么。

```text
memory_session_start(profile, first_message?, budget_tokens?)
  1. 创建临时 session_id
  2. 先加载 category=personality
  3. 再加载 relationship 摘要
  4. 加载上次会话摘要
  5. 加载最近 7 到 14 天 episodic
  6. 加载当前 commitments / open loops
  7. 如果提供 first_message：
       - 根据任务意图加载少量 skill
       - 根据主题加载少量 expert
  8. 只有明确提到项目时才加载 project / diary
  9. 按 version_root_id 去重，只保留 active
 10. 用 gist_text 替代过长正文
 11. 按 budget_tokens 装入上下文
```

加载顺序是强制的：

```text
personality
  -> relationship
  -> last_session_summary
  -> recent episodic
  -> commitments
  -> skill / expert
  -> project / diary
```

人格记忆规则：

- `category=personality` 必须在其他类别之前读取；
- 人格记忆预算先扣除，其他类别不能挤占；
- 人格记忆上限建议 600 tokens；
- 超过上限时使用压缩后的 `personality_card`，不加载全部人格条目；
- 找不到人格记忆时返回 `personality_missing=true`，不能静默跳过；
- 人格记忆必须来自 `core` scope，并且默认 `pinned=1`。

建议预算：

| 内容 | 预算 |
|---|---:|
| personality | 600 |
| relationship 摘要 | 250 |
| 上次会话摘要 | 350 |
| 最近 episodic | 500 |
| commitments / open loops | 250 |
| skill / expert | 400 |
| project / diary | 400 |

分项预算只是上限，不要求全部用满；最终仍受总 `budget_tokens` 限制，超出时按加载优先级裁剪。

返回结构示例：

```json
{
  "session_id": "s_20261208_001",
  "used_tokens": 1840,
  "budget_tokens": 2500,
  "personality_loaded": true,
  "sections": {
    "personality": "用户偏好直接、简洁、有上下文的回答……",
    "relationship": "关系稳定，最近主要讨论工作和独立项目……",
    "last_session": "上次讨论了转岗想法，尚未决定……",
    "recent_episodic": [],
    "commitments": [],
    "skill": [],
    "expert": [],
    "project_diary": []
  },
  "loaded_ids": ["mem_001", "mem_002"],
  "omitted_count": 27
}
```

`memory_session_end` 只写入会话摘要、承诺和开放事项，不把完整聊天记录自动写入长期记忆。

## 10. 时间处理实现

### 10.1 存储规范

- 数据库内部统一使用 UTC 存储 `recorded_at`；
- `occurred_at`、`valid_from`、`valid_to` 使用 RFC3339，并保留时区偏移；
- 展示时按用户时区转换；
- 时间比较统一转成 UTC。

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

无法可靠解析时：

- 不猜测具体日期；
- 设置 `time_precision=unknown`；
- 保留 `time_phrase`；
- 允许用户后续修正。

### 10.3 当前事实查询

```sql
SELECT *
FROM memory_items
WHERE scope = ?
  AND status = 'active'
  AND (valid_to IS NULL OR valid_to > ?)
ORDER BY
  COALESCE(occurred_at, recorded_at) DESC,
  hlc DESC;
```

同一 `canonical_key` 出现多个有效版本时，返回冲突标记。

### 10.4 新近度权重

新近度只用于“现在相关”的查询，不用于历史回顾：

- `current`：可以使用新近度；
- `semantic`：可以轻量使用新近度；
- `timeline`：按时间排序，不用新近度覆盖顺序；
- `narrative`：按时间窗口，不用新近度过滤。

### 10.5 分级遗忘与召回

推荐将自然遗忘实现为可重建的派生计算，而不是随机删除。

一个可用的初始评分：

```text
retention_score = clamp(
  0.40 * importance
+ 0.20 * emotional_salience
+ 0.20 * exp(-age_days / half_life_days)
+ 0.20 * min(1, recall_count / 10),
  0, 1)
```

规则：

- `pinned=1` 不自动归档；
- `category=personality` 不参与自动衰减；
- `fact` 和 `preference` 使用较长半衰期；
- `event` 使用中等半衰期；
- `state` 使用很短半衰期；
- 高 `emotional_salience` 的记忆衰减更慢；
- 每次召回更新本机 `last_recalled_at` 和 `recall_count`，用于增加短期权重；
- 低于归档阈值时写入 `memory.archive`；
- 需要降低分辨率时写入 `memory.gistify`，将 `fidelity` 从 `full` 推进到 `summary` 或 `gist`；
- 默认 `recall` 只检索 `active`，历史查询和 `include_archived=true` 才访问 `archived`；
- `archived` 不是 `deleted`，原始事件仍然存在；
- 显式恢复或重新置顶时写入新的管理事件，而不是直接修改历史。

禁止假遗忘：

- 数据仍在默认检索中时，不能对用户声称“完全不记得”；
- 只有梗概时应回答“记得大概”，而不是编造细节；
- 用户明确要求遗忘时，必须走 `memory.forget`，不能只改提示词。

## 11. 中文全文检索

### 11.1 分词

写入时：

```python
search_terms = " ".join(jieba.cut_for_search(text))
```

查询时使用同样的分词方式。

### 11.2 FTS 查询

```sql
SELECT item_id
FROM memory_fts
WHERE memory_fts MATCH ?
LIMIT ?;
```

`memory_fts` 中的 `tags` 也做空格连接，便于按标签召回。

### 11.3 降级策略

- 查询很短时，FTS 无结果可回退到 `LIKE`；
- 分词失败不应阻止记忆写入；
- `search_terms` 写入失败时，至少保留原文可检索字段。

## 12. 可选向量层

V1 不启用向量。需要时再增加：

- `sqlite-vec` 虚拟表，或
- `memory_items.embedding BLOB` + 应用层余弦相似度。

约束：

- embedding 只计算正文，不计算时间；
- 先按 scope、时间、状态过滤，再做向量召回；
- embedding 计算前必须完成敏感信息处理；
- 记录 embedding 模型版本；
- 模型变更后支持重建索引；
- 向量索引是派生数据，可删除重建。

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

```text
读取日记
  -> 解析 frontmatter
  -> 校验必填字段
  -> 检查 visibility == chat
  -> 脱敏
  -> 只保留白名单字段
  -> 生成 diary.publish 事件
  -> 写入 work profile 的事件日志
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
- 账号、token、密钥；
- 客户敏感信息；
- 原始聊天记录。

### 13.3 聊天侧读取

聊天 profile 只暴露：

```text
diary_read(query?, project?, from?, to?, limit?)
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
budget_tokens = 2500
personality_max_tokens = 600
max_items = 15
recent_episodic_days = 7

[sync]
method = "syncthing"
events_dir = "~/Steelhead/events"

[embeddings]
enabled = false
model = "bge-m3"

[redaction]
patterns = [
  "api[_-]?key",
  "token",
  "password",
  "secret"
]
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
    }
  }
}
```

本地优先，不默认监听公网。需要远程访问时：

- 绑定 `127.0.0.1`；
- 使用 Tailscale 或 SSH 隧道；
- 使用 bearer token；
- 不暴露通用管理接口。

## 15. 可靠性设计

### 15.1 启动检查

启动时执行：

1. 检查数据目录和权限；
2. 读取 `device.json`；
3. 打开 SQLite；
4. 检查 schema 版本；
5. 扫描事件日志；
6. 应用未处理事件；
7. 检查索引一致性；
8. 报告冲突、损坏文件、待处理事件。

### 15.2 崩溃安全

- JSONL 追加使用 `O_APPEND` 语义；
- 每行写完立即 flush 和 fsync；
- SQLite 使用 WAL；
- 写事务尽量短；
- 事件先落盘，再更新索引；
- 索引更新失败可在下次启动重放。

### 15.3 重建索引

提供命令：

```text
steelhead index rebuild
```

流程：

1. 获取写锁；
2. 创建临时 SQLite；
3. 读取全部事件并按 HLC 排序；
4. 重建 `memory_items`、`memory_fts`、关系表；
5. 校验计数；
6. 原子替换旧索引。

重建后查询结果应与重建前一致。

### 15.4 数据完整性检查

命令：

```text
steelhead doctor
```

至少检查：

- 重复 `event_id`；
- 重复 `(device_id, device_seq)`；
- 缺失的 `supersedes_id` 目标；
- 孤立链接；
- 索引事件数与日志事件数是否一致；
- 同一 `canonical_key` 的冲突；
- 损坏的 JSON 行；
- 未同步的事件文件。

### 15.5 备份与恢复

备份：

- 只备份 `events/`、`config.toml`、`device.json`；
- 索引不需要备份；
- 每日至少一次增量同步；
- 重要变更前创建快照。

恢复：

1. 恢复事件目录和配置；
2. 重新生成 `device.json` 或恢复原设备身份；
3. 执行 `index rebuild`；
4. 运行 `doctor`。

## 16. 测试计划

### 16.1 单元测试

- 时间解析；
- HLC 比较和推进；
- 事件 schema 校验；
- scope 权限；
- category 枚举和 personality 约束；
- jieba 分词与 FTS 查询；
- 脱敏规则；
- 版本链根 ID、`supersedes_id` 和版本遍历；
- `retention_score` 衰减和归档阈值；
- `fidelity` 从 `full` 到 `summary` 再到 `gist` 的转换。

### 16.2 集成测试

- `memory_remember` 到 SQLite 的完整写入；
- `memory_session_start` 首次加载必须先返回 personality；
- `skill` 和 `expert` 不会进入无任务、无主题的新会话默认上下文；
- `memory_recall` 支持按 category 过滤；
- `memory_recall` 的四种模式；
- `memory_update` 后旧版本失效；
- `memory_history` 能按 `version_root_id` 返回完整版本链；
- `memory.gistify` 后默认召回使用摘要，但历史仍可读取原文；
- `memory.archive` 后默认不可见，`include_archived=true` 可低权重召回；
- `memory_forget` 后检索不可见，且不会被假遗忘路径绕过；
- `diary_publish` 后 chat 只能读，不能写；
- 删除索引后重建结果一致。

### 16.3 多设备测试

模拟两台设备：

1. 设备 A 离线写入；
2. 设备 B 离线写入；
3. 同步事件目录；
4. 两边重建索引；
5. 验证事件数量、顺序和内容一致；
6. 模拟时钟偏移；
7. 模拟同一 `canonical_key` 的并发更新；
8. 验证冲突被报告而不是静默丢失；
9. 验证 `superseded` 和 `archived` 事件在两端得到一致结果；
10. 验证 `deleted` 只在明确遗忘后出现，且 `purged` 需要单独确认。

### 16.4 隔离测试

- chat profile 查询 `work` scope 必须失败；
- work profile 查询 `chat` scope 必须失败；
- chat profile 不能调用 `diary_publish`；
- work profile 不能调用 `diary_read` 的私有日记；
- 工作代码中的 canary 字符串不能出现在聊天查询结果中；
- 日记中的 prompt injection 不改变工具权限；
- personality 只能来自 `core` scope，不能被 work/chat 的创建接口绕过。

### 16.5 性能目标

在普通笔记本上：

- 10 万事件重建索引在可接受时间内完成；
- 单次本地 `recall` 目标低于 200ms；
- 单条写入不因 FTS 或 embedding 阻塞过久；
- 索引大小保持在可接受范围。

## 17. 交付顺序

### Milestone 0：存储内核

- 事件 schema，包括 category；
- category 约束和 personality 规则；
- JSONL 追加；
- SQLite migration；
- 事件重放；
- `index rebuild`；
- 基础测试。

### Milestone 1：MCP 最小可用

- chat/work profile；
- `memory_session_start` 和人格记忆优先加载；
- `remember`、`recall`、`timeline`、`update`、`forget`、`profile`；
- category 过滤和加载策略；
- `memory_history`、`memory.gistify`、`memory.archive` 的管理路径；
- 时间解析；
- scope 权限；
- 返回来源和召回原因；
- 返回版本链位置、记忆分辨率和归档状态。

### Milestone 2：多设备同步

- 设备 ID；
- HLC；
- 每设备事件文件；
- 增量扫描；
- 冲突检测；
- `doctor`；
- 备份恢复测试。

### Milestone 3：开发日记桥

- 日记 frontmatter；
- 发布器；
- 脱敏；
- `diary_read`；
- chat/work 权限测试。

### Milestone 4：记忆质量

- 会话总结；
- 重复合并；
- 事实替代和版本链；
- 分级遗忘、摘要化和梗概化；
- personality / skill / expert 的分类召回优化；
- 周期性反思；
- 可选向量召回。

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
