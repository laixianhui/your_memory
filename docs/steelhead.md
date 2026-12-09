# Steelhead 单实例架构：流程图与时序图

- 状态：Draft v0.3
- 关联文档：`docs/01-design.md`、`docs/02-technical-implementation.md`
- 架构：单实例 MCP Server + Tailscale 远程访问 + SQLite WAL

## 1. 系统整体架构与隔离边界

```mermaid
flowchart LR
    subgraph Clients["客户端"]
        Chat["聊天客户端"]
        Work["工作客户端"]
        CLI["本地管理 CLI"]
    end

    subgraph Server["单实例 Steelhead MCP Server"]
        Endpoint["MCP Endpoint<br/>session / auth"]
        Policy["Profile + scope + category 策略"]
        Runtime["Memory Runtime"]
    end

    subgraph Store["SQLite 单实例存储"]
        DB[("steelhead.sqlite<br/>WAL")]
        FTS["memory_fts<br/>中文关键词索引"]
        Snap["snapshots/profile.md<br/>派生画像"]
        Backup["backups/<br/>加密备份"]
    end

    Chat -->|"Tailscale HTTPS"| Endpoint
    Work -->|"Tailscale HTTPS"| Endpoint
    Chat -->|"本地 stdio / 127.0.0.1"| Endpoint
    Work -->|"本地 stdio / 127.0.0.1"| Endpoint
    CLI -->|"本地管理"| Runtime

    Endpoint --> Policy
    Policy --> Runtime
    Runtime --> DB
    Runtime --> FTS
    Runtime --> Snap
    DB -.->|"SQLite 在线备份"| Backup

    Chat -.->|"可读 core / chat / diary 只读"| Policy
    Work -.->|"可读 core / work / diary"| Policy
```

关键点：

- 只有一个权威 MCP Server 和一个 SQLite 数据库。
- 多设备通过 Tailscale 访问同一个实例，不维护多个可写副本。
- 不直接同步 SQLite 文件，不使用 Syncthing/Git 运行时同步。
- 服务器不可达时返回 `SERVER_UNAVAILABLE`，不进行本地写入。

## 2. 会话启动、记忆写入与 core 审批

```mermaid
sequenceDiagram
    autonumber
    participant Client as 聊天/工作客户端
    participant MCP as steelhead-mcp
    participant DB as SQLite
    participant CLI as 本地 CLI

    Note over Client,DB: 阶段 1：会话启动与人格优先加载
    Client->>MCP: memory_recall(query) 无有效 session_id
    MCP->>DB: 读取 personality 与 profile 启动包
    DB-->>MCP: 启动包
    MCP->>DB: 执行 keyword / current / timeline 检索
    DB-->>MCP: 返回 items，fidelity!=full 只给 gist
    MCP-->>Client: session_bootstrap + session_id + items

    Note over Client,DB: 阶段 2：写入记忆
    Client->>MCP: memory_remember(session_id, scope, category, ...)
    MCP->>MCP: 校验 profile、scope×category 和 canonical_key
    MCP->>DB: BEGIN IMMEDIATE
    MCP->>DB: 追加 memory_events
    MCP->>DB: 更新 memory_items / memory_fts / derivations
    MCP->>DB: COMMIT
    MCP-->>Client: item_id

    opt 写入 scope=core
        Note over DB: 新版本 status=pending<br/>旧批准版本继续有效
        CLI->>DB: steelhead review -> memory.review approve/reject
        DB-->>CLI: 更新 review 结果
    end

    Note over Client,DB: 阶段 3：会话结束
    Client->>MCP: memory_session_end(summary, open_loops, used_ids)
    MCP->>DB: 写会话摘要、open loops、memory.reinforce
    MCP-->>Client: done
```

## 3. 启动包 Token 预算与分层装填

```mermaid
flowchart TD
    Start(["memory_session_start<br/>读取 profile 与预算"]) --> Personality["第 1 层：personality<br/>硬上限 600 tokens"]
    Personality --> Card{"人格卡存在?"}
    Card -->|"是"| UseCard["加载人格卡"]
    Card -->|"否"| Evidence["加载人格证据<br/>截断到 600 tokens<br/>返回 personality_card_missing=true"]
    UseCard --> Layer2["第 2 层：relationship 摘要<br/>或当前项目状态"]
    Evidence --> Layer2
    Layer2 --> Layer3["第 3 层：上次会话摘要"]
    Layer3 --> Layer4["第 4 层：最近 episodic"]
    Layer4 --> Layer5["第 5 层：commitments / open loops"]
    Layer5 --> Trigger{"first_message 有明确任务或主题?"}
    Trigger -->|"是"| Layer6["第 6 层：skill / expert"]
    Trigger -->|"否"| Project{"明确提到项目?"}
    Layer6 --> Project
    Project -->|"是"| Layer7["第 7 层：project / diary"]
    Project -->|"否"| Pack
    Layer7 --> Pack["按总预算装填<br/>返回 loaded_ids 与 omitted_count"]
```

规则：

- 每层预算都是上限，总预算达到后跳过后续层。
- personality 先扣除预算，不会被其他类别挤占。
- `pending`、`rejected`、`superseded`、`archived`、`stale`、`deleted`、`purged` 不进入默认启动包。
- 未批准的 `core` 记忆不进入启动包。

## 4. 单实例事件应用与状态机

```mermaid
flowchart TD
    Event["MCP 写操作"] --> Validate{"schema / scope×category / session 合法?"}
    Validate -->|"否"| Reject["返回错误<br/>不写数据库"]
    Validate -->|"是"| Tx["BEGIN IMMEDIATE"]

    Tx --> Append["追加 memory_events<br/>seq 自增"]
    Append --> Apply["更新 memory_items"]
    Apply --> FTS["更新 memory_fts<br/>full 用正文，gist 用 gist_text"]
    FTS --> Deriv["更新 memory_derivations"]
    Deriv --> Commit["COMMIT"]
    Commit --> Return["返回 item_id / 结果"]

    Apply --> State["状态机"]
    State --> Active["active"]
    State --> Pending["pending"]
    State --> Rejected["rejected"]
    State --> Superseded["superseded"]
    State --> Archived["archived"]
    State --> Stale["stale"]
    State --> Deleted["deleted"]
    State --> Purged["purged"]

    Active -->|"core update"| Pending
    Pending -->|"memory.review approve"| Active
    Pending -->|"memory.review reject"| Rejected
    Active -->|"non-core update"| Superseded
    Active -->|"memory.archive"| Archived
    Active -->|"memory.forget"| Deleted
    Deleted -->|"steelhead purge"| Purged
    Active -->|"memory.gistify"| Gist["fidelity summary/gist"]
    Gist -->|"memory.restore"| Active
```

单实例下没有 HLC、设备序号、乱序到达和跨设备分叉合并。所有顺序由 `memory_events.seq` 决定。

## 5. 遗忘、恢复与单机清理

```mermaid
sequenceDiagram
    autonumber
    participant User as 用户
    participant MCP as steelhead-mcp
    participant Maint as 维护模式
    participant CLI as 本地 CLI
    participant DB as SQLite

    Note over User,DB: 场景 A：自然遗忘
    Maint->>DB: maintenance_next_task
    DB-->>Maint: 待梗概化记忆
    Maint->>DB: memory.gistify / gist_text
    DB-->>User: MCP 只返回 gist_text
    User->>CLI: steelhead show --raw <id>
    CLI->>DB: 本地读取原文
    User->>CLI: steelhead restore <id>
    CLI->>DB: memory.restore，恢复 full 与 FTS

    Note over User,DB: 场景 B：明确遗忘与 purge
    User->>MCP: memory.forget(id, granularity=chain)
    MCP->>DB: 整链标记 deleted
    MCP->>DB: 派生记忆标 stale 或 deleted
    User->>CLI: steelhead purge <forget_event_id>
    CLI->>DB: 单事务清理正文、FTS、derivations
    CLI->>DB: 写 memory.purge 审计事件
    CLI-->>User: 提示清理外部备份
```

关键点：

- 梗概化后 MCP 只能访问 `gist_text`。
- 原文只通过本地 CLI 审计，不经过模型。
- purge 不需要跨设备 ack，也不改写其他设备文件。

## 6. SQLite 表关系

```mermaid
erDiagram
    memory_events ||--o{ memory_items : "seq 对应创建/更新事件"
    memory_items ||--o| memory_fts : "item_id 建索引"
    memory_items ||--o{ memory_items : "version_root_id / supersedes_id"
    memory_items ||--o{ memory_derivations : "source_id"
    memory_items ||--o{ memory_derivations : "derived_id"
    sessions ||--o{ memory_events : "session 审计"

    memory_events {
        INTEGER seq PK "自增顺序"
        TEXT event_id "UUIDv7"
        TEXT recorded_at "UTC 时间"
        TEXT event_type "create/update/review/..."
        TEXT session_id "可选会话关联"
        TEXT target_id "可选目标记忆"
        TEXT scope "core/chat/work/diary"
        TEXT category "personality/skill/expert/..."
        TEXT kind "fact/event/preference/..."
        TEXT payload_json "事件正文"
        TEXT purged_json "purge 审计"
    }

    memory_items {
        TEXT item_id PK "同创建 event_id"
        TEXT version_root_id "版本链根"
        TEXT supersedes_id "替代目标"
        INTEGER updated_event_seq "最新事件序号"
        TEXT scope "访问边界"
        TEXT category "记忆类别"
        TEXT kind "结构类型"
        TEXT status "active/superseded/..."
        TEXT fidelity "full/summary/gist"
        TEXT text "原文或审计正文"
        TEXT gist_text "MCP 可见摘要"
        INTEGER sort_ms "UTC 排序时间"
        TEXT visibility "chat/private"
        TEXT project "项目名"
    }

    memory_fts {
        TEXT item_id "记忆 ID"
        TEXT category "类别"
        TEXT terms "正文分词"
        TEXT tag_terms "标签分词"
    }

    memory_derivations {
        TEXT derived_id "派生产物"
        TEXT source_id "来源记忆"
        TEXT source_fidelity "来源分辨率"
    }

    sessions {
        TEXT session_id PK "会话 ID"
        TEXT profile "chat/work"
        TEXT started_at "开始时间"
        TEXT last_active_at "最后活动"
    }
```
