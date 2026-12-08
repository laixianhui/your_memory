# Steelhead 个人记忆框架：架构流程图与时序图

* 状态：Draft v0.2
* 关联文档：`docs/01-design.md`、`docs/02-technical-implementation.md`
* 用途：通过流程图、时序图与数据表关系图，直观呈现 Steelhead 的隔离边界、会话启动装填、两阶段纯函数状态机与多设备同步清理闭环。

## 1. 系统整体架构与隔离流向图

展示物理组件、双 Profile 硬隔离边界、单向开发日记桥，以及「事件日志为唯一事实来源、SQLite 为本机可重建索引」的存储边界。

```mermaid
flowchart LR
    subgraph Clients["客户端与本地管理"]
        ChatClient["聊天客户端 (Chat LLM)"]
        WorkClient["工作客户端 (Work LLM)"]
        CLI["本地 CLI (steelhead)<br/>review / restore / purge / doctor / rebuild"]
    end

    subgraph MCP["Steelhead MCP 进程（同一可执行文件）"]
        ChatMCP["steelhead-mcp<br/>--profile chat"]
        WorkMCP["steelhead-mcp<br/>--profile work"]
    end

    subgraph Storage["本地数据目录 ($STEELHEAD_HOME)"]
        Lock["index/write.lock<br/>(OS 排他锁，不同步)"]
        Events["events/device_id/YYYY-MM.jsonl<br/>(唯一事实来源，Syncthing/Git 同步)"]
        SQLite[("index/memory.sqlite<br/>(本机可重建索引 + FTS5)")]
        Profile["snapshots/profile.md<br/>(人类可读画像快照，可重建)"]
        Quarantine["quarantine/<br/>(非法/损坏事件隔离区)"]
    end

    ChatClient <-->|"可读: core, chat, diary(只读)<br/>可写: chat, core(确认+审批)"| ChatMCP
    WorkClient <-->|"可读: core, work, diary<br/>可写: work, diary, core(受控+脱敏)"| WorkMCP

    WorkMCP -.->|"单向脱敏投影<br/>(白名单 + 脱敏校验 + 删除比例<=50%)"| DiaryBridge(("diary scope"))
    DiaryBridge -.->|"只读 external_reference"| ChatMCP

    ChatMCP --> Lock
    WorkMCP --> Lock
    CLI --> Lock

    Lock -->|"1. 持锁读尾部 seq & HLC<br/>2. 追加 JSONL + fsync"| Events
    Events -->|"3. 两阶段重放<br/>(链内折叠 + 跨链计算)"| SQLite
    Events -.->|"校验失败 / 损坏行"| Quarantine
    SQLite -->|"查询 / 召回 / 启动包"| ChatMCP
    SQLite -->|"查询 / 召回 / 启动包"| WorkMCP
    SQLite -.->|"派生生成"| Profile
```

**关键要点：**

* `events/` 是唯一需要跨设备同步的目录；`index/`（含 `memory.sqlite` 和 `write.lock`）、`snapshots/`、`logs/`、`quarantine/` 均为本机派生或本地状态，严禁同步。
* Profile 权限由启动参数 `--profile` 锁定，工具参数不暴露 `profile`，模型无法跨模式读写。
* `restore`、`purge`、`review` 仅存在于本地 CLI，不向模型暴露。

## 2. 日常会话、记忆写入与 `core` 审批流程

展示一次完整会话中的三个关键阶段：自动启动包兜底（人格优先）、同机双进程并发安全写入、`core` 修改的人工审批保护，以及会话结束强化。

```mermaid
sequenceDiagram
    autonumber
    participant Client as 聊天/工作客户端
    participant MCP as steelhead-mcp
    participant Lock as index/write.lock
    participant Log as events/dev/YYYY-MM.jsonl
    participant DB as index/memory.sqlite
    participant CLI as 用户本地 CLI

    Note over Client,DB: 阶段 1：会话启动（未显式调用 session_start 时自动兜底）
    Client->>MCP: memory_recall(query) [无有效 session_id]
    MCP->>DB: 自动触发 session_bootstrap<br/>强制先加载 personality (<=600 tokens) 再按层装填
    DB-->>MCP: 返回启动包 (含 loaded_ids, omitted_count, pending_core_reviews)
    MCP->>DB: 执行 keyword / current / timeline 检索<br/>(fidelity!=full 仅返回 gist_text)
    DB-->>MCP: 返回结果 (含 provenance, why, conflict, fidelity)
    MCP-->>Client: 返回 { session_bootstrap, session_id, items }

    Note over Client,DB: 阶段 2：写入记忆（支持同机 chat/work 双进程并发）
    Client->>MCP: memory_remember(session_id, scope, category, kind, text...)
    MCP->>MCP: 校验 profile 权限 & scope×category 矩阵<br/>校验 canonical_key 词表与本机防重
    MCP->>Lock: 获取 OS 原生排他文件锁 (flock / LockFileEx)
    MCP->>Log: 读本设备最新非空月份文件尾部的 device_seq 与 HLC
    MCP->>Log: device_seq+1，推进 HLC，追加一行 JSON + fsync
    MCP->>Lock: 释放文件锁
    MCP->>DB: 事务内写入 events -> 第一阶段链内折叠 -> 第二阶段跨链计算 -> 更新 FTS5
    MCP-->>Client: 返回 item_id

    opt 若写入 scope=core（人格证据、通用偏好或人格卡更新）
        Note over DB: 新版本 pending_review=1，不进入启动包<br/>旧版已批准记忆继续保持 active
        CLI->>Log: 用户执行 steelhead review，写入 memory.review(approve/reject)
        CLI->>DB: 重放该链：approve 后旧版才变为 superseded；<br/>reject 则新版变为 deleted，旧版不受影响
    end

    Note over Client,DB: 阶段 3：会话结束与召回强化
    Client->>MCP: memory_session_end(session_id, summary, open_loops, used_ids)
    MCP->>Log: 写入会话摘要 (memory.reflect) + 强化事件 (memory.reinforce)
    MCP->>DB: 更新摘要派生关系与第二阶段 recall_count 统计
    MCP-->>Client: 返回确认
```

## 3. 启动包 Token 预算与分层装填逻辑

展示 `memory_session_start`（及自动 `session_bootstrap`）如何按 profile 配方与固定优先级装填上下文，确保人格记忆不被挤占且严格控制 token 预算。

```mermaid
flowchart TD
    Start(["触发 memory_session_start<br/>读取 profile 配置与总预算 budget_tokens"]) --> CheckBudget{"budget_tokens < 600?"}
    CheckBudget -->|"是"| FlagSmall["标记 budget_too_small=true<br/>(层 1 仍强制装入)"]
    CheckBudget -->|"否"| LoadL1
    FlagSmall --> LoadL1

    LoadL1["【层 1】加载 personality (预算上限 600)<br/>仅加载 pending_review=0 的记录<br/>(work profile 仅取 communication / work_style 等分段)"] --> HasCard{"存在已批准的<br/>personality.card?"}
    HasCard -->|"是"| UseCard["装入人格卡"]
    HasCard -->|"否"| FallbackEv["加载已批准人格证据并截断至 600 tokens<br/>标记 personality_card_missing=true<br/>生成人格卡维护任务"]

    UseCard --> CheckPending["检查超时未确认的 core 记忆<br/>写入 pending_core_reviews 提醒列表"]
    FallbackEv --> CheckPending

    CheckPending --> LoopLayers["按层号依次装填后续层 (每层独立上限，余量不转结)：<br/>层 2: relationship 摘要(250) / 活跃项目状态(400)<br/>层 3: 上次会话摘要(350)<br/>层 4: 最近 7-14 天 episodic(500)<br/>层 5: commitments / open loops(250)<br/>层 6: first_message 触发的 skill / expert(400)<br/>层 7: 明确提及项目时的 diary / project 详情(400)"]

    LoopLayers --> CheckTotal{"累计 used_tokens<br/>已达总预算?"}
    CheckTotal -->|"是"| SkipRest["跳过剩余所有层<br/>累加 omitted_count"]
    CheckTotal -->|"否"| TryItem["按本层排序逐条装填<br/>(排除 superseded/archived/stale/deleted/purged/未批准)"]

    TryItem --> FitCheck{"单条是否超出<br/>本层或总预算剩余?"}
    FitCheck -->|"未超出"| AddItem["装入条目，记录 loaded_ids<br/>固定估算: 中文 1字≈1 token, 其他 len/4"]
    FitCheck -->|"超出"| TryGist{"尝试替换为<br/>gist_text 后能否装下?"}
    TryGist -->|"可以"| AddGist["装入 gist_text，记录 loaded_ids"]
    TryGist -->|"仍放不下"| OmitItem["跳过该条，不截断半句<br/>omitted_count + 1"]

    AddItem --> MoreItems{"本层或后续层<br/>还有候选?"}
    AddGist --> MoreItems
    OmitItem --> MoreItems
    MoreItems -->|"是"| CheckTotal
    MoreItems -->|"否"| Output
    SkipRest --> Output

    Output(["返回启动包 JSON<br/>{ session_id, used_tokens, budget_tokens, sections, loaded_ids, omitted_count }"])
```

## 4. 核心内核：事件应用与两阶段状态机

这是 Milestone 0 的核心数据流。通过将状态派生拆分为「第一阶段：链内折叠」与「第二阶段：跨链计算」，配合 `pending_events` 与 `tail_sha256`，保证乱序增量应用与全量重建结果逐行一致。

```mermaid
flowchart TD
    Start(["扫描 events/**/*.jsonl"]) --> CheckTail{"校验 event_files.tail_sha256<br/>且 file_size >= byte_offset?"}
    CheckTail -->|"一致（正常追加）"| ReadNew["从 byte_offset 读取新增完整行"]
    CheckTail -->|"不一致 / 变小（如 purge 改写）"| ReadZero["从偏移 0 重新扫描全文件"]

    ReadNew --> Parse["JSON 解析与分支校验"]
    ReadZero --> Parse

    Parse --> Branch{"是否带 purged 字段?"}
    Branch -->|"是（存根分支）"| ValidStub{"结构字段完整 & payload=null<br/>& by_event_id 有效?"}
    Branch -->|"否（普通分支）"| ValidNormal{"Schema 与 scope×category 合法<br/>& 非 MCP 写入的 restore?"}

    ValidStub -->|"否"| Quar["整行移入 quarantine/<br/>由 doctor 报告"]
    ValidNormal -->|"否"| Quar

    ValidStub -->|"是"| Dedupe
    ValidNormal -->|"是"| Dedupe

    Dedupe{"event_id 是否已存在?"}
    Dedupe -->|"已存在且内容一致"| Skip(["跳过"])
    Dedupe -->|"已存在但同 ID 不同普通内容"| Quar
    Dedupe -->|"已存在且新行为存根替换"| TargetCheck
    Dedupe -->|"新事件"| TargetCheck

    TargetCheck{"目标 target_id / target_ids<br/>是否均已存在于 memory_items?"}
    TargetCheck -->|"任一缺失（乱序先到）"| Pending["持久化写入 pending_events 表<br/>(waiting_for = 缺失 ID)<br/>不写 events 表，游标照常前移"]
    TargetCheck -->|"全部满足（或 create/系统事件）"| WriteEvent["事务内写入 events 表<br/>派生 chain_key"]

    WriteEvent --> Phase1["【第一阶段：链内折叠 fold(chain_events)】<br/>仅读取本 chain_key 事件，按 HLC 排序重放<br/>产出: fold_status, pending_review, fidelity, gist_text, 分叉结构<br/>核心规则: core 仅已批准版本替代父版本；待审/被拒不影响父版本"]

    Phase1 --> Phase2["【第二阶段：跨链计算 cross(...)】<br/>1. 合并组传递遗忘（跨链 resolve 合并的链随 chain forget 一并删除）<br/>2. 冲突组计算 conflict & is_preferred（同链分叉 + 同键并发 create）<br/>3. 派生记忆拓扑级联（来源被删或 fidelity 降级 -> stale / deleted）<br/>4. 聚合 memory.reinforce 产出 recall_count & last_recalled_at"]

    Phase2 --> FTS["更新 memory_fts<br/>(full 索引正文分词；fidelity!=full 仅索引 gist_text 分词)"]
    FTS --> Release["检查 pending_events：<br/>释放 waiting_for = 本次新建 item_id 的乱序事件<br/>递归走应用流程"]
    Release --> Commit(["事务 Commit & 更新 event_files 游标与 tail_sha256"])
```

## 5. 多设备同步、自然遗忘与物理清理

展示去中心化多设备场景下的三个高风险闭环：离线并发分叉合并、防「假遗忘」的整链梗概化，以及包含已退役设备在内的跨设备物理清理（Purge）。

```mermaid
sequenceDiagram
    autonumber
    participant DevA as 主力机 (Leader 设备)
    participant Sync as Syncthing / Git
    participant DevB as 备用机 (或已退役设备)
    participant Maint as 维护会话 (--maintenance)
    participant User as 用户 (本地 CLI)

    Note over DevA,DevB: 场景 A：多设备离线并发修改与分叉合并
    DevA->>DevA: 离线更新 v1 -> v2a (写 devA/2026-12.jsonl)
    DevB->>DevB: 离线更新 v1 -> v2b (写 devB/2026-12.jsonl)
    DevA->>Sync: 推送 events/ 目录（不同步 SQLite）
    Sync-->>DevA: 拉取 events/ 目录
    DevB->>Sync: 推送 events/ 目录
    Sync-->>DevB: 拉取 events/ 目录
    DevA->>DevA: 两阶段重放：v2a & v2b 均为 active + conflict=1<br/>HLC 最大者 is_preferred=1
    User->>DevA: 调用 memory_resolve([v2a, v2b], 合并正文)
    DevA->>DevA: 生成 v3；v2a/v2b 永久 superseded，conflict=0

    Note over DevA,Maint: 场景 B：自然遗忘（整链梗概化，杜绝假遗忘）
    DevA->>Maint: maintenance_next_task()（仅 Leader 自动调度）
    Maint-->>DevA: maintenance_submit(整链每个 full 版本的 gist_text)
    DevA->>DevA: 写 memory.gistify -> 移除 FTS 原文<br/>派生反思标为 stale -> 所有 MCP 工具仅返回 gist_text
    opt 用户主动提醒模型
        User->>DevA: 本地 CLI 执行 steelhead show --raw / restore
        DevA->>DevA: 写 memory.restore (client=cli) -> 恢复 full 与 FTS 原文
    end

    Note over DevA,User: 场景 C：明确遗忘与跨设备物理清理 (Purge)
    User->>DevA: memory_forget(id, granularity=chain)
    DevA->>DevA: 整链 + 跨链合并组标为 deleted；派生记忆标 stale/deleted
    User->>DevA: 本地 CLI 执行 steelhead purge <forget_id>（确认不可逆）
    DevA->>Sync: 写入 memory.purge_request（列出所有受影响 event_id）
    DevA->>DevA: 将本机文件中受影响事件 payload 改为存根，清本机缓存<br/>写 memory.purge_ack(DevA)
    alt DevB 处于活跃状态
        Sync-->>DevB: 同步到 purge_request
        DevB->>DevB: 改写自己文件为存根，清本机索引/日志/备份<br/>写 memory.purge_ack(DevB)
    else DevB 已退役 (device.retire)
        DevA->>DevA: Leader 代为改写 DevB 文件为存根<br/>写 memory.purge_ack(DevB, proxy=DevA)
    end
    DevA->>DevA: purge_request 涉及设备全部 ack -> 状态收敛为 purged
```

## 6. 核心 SQLite 索引表 E-R 关系图

展示 `index/memory.sqlite` 中主要表之间的主键、逻辑外键与派生关系，便于 Milestone 0 编写 Migration DDL 时直接对照。

```mermaid
erDiagram
    events ||--o{ memory_items : "两阶段折叠派生 (created/updated_event_id)"
    memory_items ||--o| memory_fts : "按 fidelity 索引分词 (item_id)"
    memory_items ||--o{ memory_items : "版本链 (version_root_id / supersedes_id)"
    memory_items ||--o{ memory_derivations : "作为来源 (source_id)"
    memory_items ||--o{ memory_derivations : "作为派生产物 (derived_id)"
    memory_items ||--o{ pending_events : "到达后释放等待 (waiting_for)"
    devices ||--o{ events : "设备归属 (device_id)"
    devices ||--o{ purge_acks : "确认清理 (device_id)"
    devices ||--o{ event_files : "文件归属 (device_id)"

    events {
        TEXT event_id PK "UUIDv7 全局唯一"
        TEXT device_id "写入设备 ID"
        INTEGER device_seq "设备内单调递增序号"
        TEXT hlc "混合逻辑时钟"
        TEXT event_type "15 种事件类型"
        TEXT scope "core/chat/work/diary"
        TEXT category "6 种记忆类别"
        TEXT kind "7 种结构类型"
        TEXT target_id "单目标 ID（顶层保留）"
        TEXT target_ids_json "多目标 ID 数组"
        TEXT chain_key "链折叠分组键"
        TEXT payload_json "正文 JSON（存根为 'null'）"
        TEXT purged_json "存根元信息"
    }

    memory_items {
        TEXT item_id PK "等于创建它的 event_id"
        TEXT version_root_id "版本链根 ID"
        TEXT scope "访问边界"
        TEXT category "加载策略分类"
        TEXT kind "数据结构类型"
        TEXT text "完整正文（CLI 审计用）"
        TEXT gist_text "梗概正文（降级后 MCP 唯一可见）"
        INTEGER sort_ms "UTC 毫秒排序列"
        INTEGER valid_to_ms "UTC 毫秒失效时间"
        TEXT fold_status "第一阶段链内状态"
        TEXT status "第二阶段最终有效状态"
        TEXT fidelity "full / summary / gist"
        INTEGER pending_review "core 待人工审批标记"
        INTEGER conflict "冲突组标记"
        INTEGER is_preferred "冲突组首选标记"
        INTEGER recall_count "由 reinforce 派生的召回次数"
        TEXT chain_max_hlc "链内最大 HLC"
    }

    memory_fts {
        TEXT item_id "UNINDEXED"
        TEXT category "UNINDEXED"
        TEXT terms "正文或 gist 的 jieba 分词"
        TEXT tag_terms "标签分词"
    }

    memory_derivations {
        TEXT derived_id PK "派生记忆 ID"
        TEXT source_id PK "来源记忆 ID"
        TEXT source_fidelity "派生时来源的 fidelity"
    }

    pending_events {
        TEXT event_id PK "乱序先到的事件 ID"
        TEXT waiting_for "缺失的目标记忆 ID"
        TEXT raw_json "原始事件 JSON 行"
        TEXT received_at "接收时间"
    }

    devices {
        TEXT device_id PK "设备唯一标识"
        TEXT display_name "设备名称"
        TEXT registered_hlc "注册 HLC"
        TEXT retired_hlc "退役 HLC（为空表示活跃）"
    }

    purge_acks {
        TEXT forget_event_id PK "遗忘事件 ID"
        TEXT device_id PK "确认清理的设备 ID"
        TEXT ack_hlc "确认 HLC"
    }

    event_files {
        TEXT path PK "JSONL 相对路径"
        TEXT device_id "归属设备"
        INTEGER byte_offset "已读字节偏移"
        INTEGER file_size "上次文件大小"
        TEXT tail_sha256 "偏移前 256 字节哈希（防改写错位）"
    }
```

> **实现提醒（Milestone 0）：**
> 1. 系统管理类事件（`device.register`、`device.retire`、`memory.reinforce`、`memory.purge_request`、`memory.purge_ack`）不属于业务记忆分类，建表与 Pydantic 建模时建议允许 `events` 表中的 `scope`、`category`、`kind` 可为空或使用独立的 `system` 枚举值。
> 2. 所有表均位于可随时删除重建的 `index/memory.sqlite` 中，唯一不可丢失的事实来源始终是 `events/` 目录下的 JSONL 日志。