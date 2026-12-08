# Steelhead 个人记忆框架：设计文档

- 状态：Draft v0.2
- 目标用户：单人、多设备、本地优先
- 对外形态：MCP Server
- 核心数据形态：线性事件时间线 + 可重建索引

## 1. 背景

Steelhead 不是一个多租户记忆平台，也不是一个大型知识库。

它要解决的是一件事：

> 用一个足够小、长期可维护的框架，让一个 AI 在多台设备上持续地理解同一个人，并且知道事情发生的时间、变化的过程和当前有效的状态。

这里的“懂我”不等于保存所有聊天记录，也不等于把所有内容塞进向量库。它更接近于：

- 记得稳定的人格、偏好和边界；
- 记得重要事件及其时间；
- 知道哪些事实已经变化；
- 在合适的时候想起合适的事；
- 能区分“我记得”“我推测”和“我不确定”；
- 不会把工作项目中的细节误当成私人关系记忆。

## 2. 设计原则

### 2.1 一个框架，不是多个系统

只有一个 MCP Server、一个记忆协议、一套事件格式。

聊天模式和工作模式是同一框架下的不同访问配置，不是两套独立产品。

### 2.2 时间是主模型

所有记忆都有时间语义。时间用于：

- 排序；
- 查询；
- 判断当前有效性；
- 识别变化；
- 组织叙事；
- 处理多设备同步。

线性时间是事实来源。向量只用于理解内容相似性，不替代时间顺序。

### 2.3 记忆是证据，不是绝对真理

每条记忆都保留来源、置信度和状态。

模型不能因为一次对话中的推测，就把它永久写成事实。用户纠正后，旧记忆应被标记为失效或被替代，而不是悄悄消失。

### 2.4 作用域隔离

一套框架内部按作用域管理记忆：

| 作用域 | 内容 | 访问规则 |
|---|---|---|
| `core` | 稳定用户偏好、语言、时区、沟通习惯 | 聊天和工作可读 |
| `chat` | 私人聊天、关系、情绪、个人事件 | 仅聊天模式可读写 |
| `work` | 项目、技术决策、任务、代码相关记忆 | 仅工作模式可读写 |
| `diary` | 脱敏后的开发日记投影 | 聊天只读，工作可写 |

隔离必须由 MCP 工具白名单和查询约束实现，不能只依赖提示词。

`scope` 与 `category` 的合法组合由 §4.1 的矩阵统一约束。`core` 只接受人格记忆和跨模式通用工作方法偏好；写入必须由用户确认，并在用户通过本地 CLI 批准（review）后才生效。

### 2.5 追加式记录，索引可重建

原始记忆采用 append-only 事件日志保存。

SQLite 只是本地索引，可以随时从事件日志重建。这样更适合：

- 多设备同步；
- 崩溃恢复；
- 数据迁移；
- 记忆审计；
- 未来升级。

### 2.6 小形态

第一版不需要：

- 独立向量数据库；
- 消息队列；
- 微服务；
- 多用户权限系统；
- 复杂知识图谱；
- 自建云服务。

一个本地进程、一份事件目录、一个 SQLite 索引即可运行。

## 3. 系统概念

```text
聊天客户端 ─┐
            ├──> Steelhead MCP Server ──> 本地 SQLite 索引
工作客户端 ─┘             │
                          ├──> events/ 追加式事件日志（事实来源）
                          └──> profile.md 用户画像快照（可重建）
```

### 3.1 MCP Server

MCP Server 是唯一记忆入口。

它负责：

- 接收记忆写入；
- 解析时间和作用域；
- 校验数据；
- 追加事件；
- 更新本地索引；
- 提供时间线、关键词、叙事和当前事实查询（V1 不含向量语义检索）；
- 在新会话首次读取时按 category 组装上下文；
- 先加载人格记忆，再加载其他类别；
- 按客户端权限限制可访问的 scope。

### 3.2 事件日志

事件日志是唯一事实来源。

每次写入都是一条不可变事件，例如：

- 新建一条记忆；
- 修改一条记忆；
- 忘记一条记忆；
- 生成一次反思；
- 发布一条开发日记。

更新不是覆盖旧内容，而是写入一条新事件，并指向被替代的旧记忆。

### 3.3 SQLite 索引

SQLite 保存：

- 当前记忆视图；
- 全文检索索引；
- 事件应用游标；
- 冲突和同步状态。

索引可以删除后重建。它不参与跨设备同步。

### 3.4 用户画像快照

`profile.md` 是从 `core` scope 生成的人类可读快照，用来快速了解“这个人是谁”。它包含一个压缩后的 `personality_card`，是新会话必须先加载的人格记忆视图。

人格卡本身是一条 `category=personality`、`kind=reflection`、`canonical_key=personality.card` 的派生记忆，按 `communication`、`values`、`boundaries`、`ai_persona`、`work_style` 分段保存，并通过 `derived_from` 指向人格证据。

`profile.md` 和人格卡都是派生产物，不是新的写入入口。用户修改画像时，应生成新的 `core` 记忆事件；人格卡由 chat profile 的维护任务重新生成，以新版本的形式更新，并且和其他 `core` 写入一样需要用户批准。
## 4. 记忆分类

记忆不能只按“事实 / 事件”来分。Steelhead 使用三个正交维度：

- `scope`：访问边界，决定谁能读写；
- `category`：记忆的性质，决定何时加载；
- `kind`：记忆的结构，决定如何存储和展示。

`scope` 与 `category` 不能混为一谈。例如，一段专家记忆可以属于 `work` scope，也可以属于 `chat` scope；一段情景记忆可以属于 `chat` scope，也可以属于 `work` scope。

### 4.1 分类总览

| category | 内容 | 默认加载策略 |
|---|---|---|
| `personality` | 用户长期人格、价值观、沟通偏好、边界；AI 的稳定人格与表达方式 | **新会话必须最先加载** |
| `relationship` | 关系状态、信任、共同经历、仪式感、敏感话题 | 默认加载摘要 |
| `episodic` | 发生过的具体事件、经历、对话片段 | 默认加载最近时间线，旧事件按需 |
| `skill` | 如何做某类事情、流程、工具使用、用户偏好的工作方法 | 任务触发后加载 |
| `expert` | 领域知识、技术事实、专业判断、参考资料 | 主题触发后加载 |
| `project` | 项目状态、决策、任务、代码相关记忆 | 项目触发后加载 |

合法 scope × category 组合：

| category | core | chat | work | diary |
|---|:---:|:---:|:---:|:---:|
| `personality` | ✓ |  |  |  |
| `relationship` |  | ✓ |  |  |
| `episodic` |  | ✓ | ✓ |  |
| `skill` | ✓ | ✓ | ✓ |  |
| `expert` |  | ✓ | ✓ |  |
| `project` |  |  | ✓ | ✓（仅 `kind=diary`） |

非法组合必须被服务端拒绝，不能静默改写 scope。

### 4.2 人格记忆

人格记忆回答的是：

> “这个人是谁，这个 AI 应该以什么方式与他相处？”

内容包括：

- 用户的长期价值观和身份认同；
- 稳定的沟通偏好；
- 明确的边界和禁忌；
- 长期目标和生活主题；
- AI 的稳定人格、语气、幽默感和表达习惯；
- 用户希望 AI 保持的关系姿态。

规则：

- **服务端保证任何一次记忆返回之前，本会话已加载人格记忆；**
- 人格记忆完成后，才加载关系、时间线和其他记忆；
- 人格记忆必须是经过整理的小型卡片，不直接堆原始对话；
- 人格记忆默认放入 `core` scope；
- 人格记忆默认 `pinned=1`；
- 人格记忆变化要慢，只接受反复证据或用户明确确认；
- 人格记忆必须可编辑、可版本化、可回滚；
- 人格记忆不参与普通自然遗忘，不会被自动归档或梗概化；
- 人格记忆有硬上限，建议不超过 600 tokens；超出时压缩成结构化人格卡，而不是无限增长。
- 人格卡不存在时，加载人格证据并截断到 600 tokens，同时返回 `personality_card_missing=true` 并生成维护任务；
- 人格证据和人格卡都只在用户批准后进入启动包；未批准的新版本不替换已批准的旧版本，被拒绝的新版本会被删除，旧版本继续有效。

人格卡按 `communication`、`values`、`boundaries`、`ai_persona`、`work_style` 分段，启动包只加载人格卡，不加载全部证据。
人格记忆不是“所有关于用户的事实”，也不是每次会话的临时情绪。它是稳定的底层画像。

### 4.3 技能记忆

技能记忆回答的是：

> “遇到这类任务时，应该怎么做？”

内容包括：

- 用户偏好的代码审查流程；
- 写文档的结构和风格；
- 调试、部署、测试的固定步骤；
- 工具使用方法；
- 某类任务的触发条件、前置条件和成功标准。

技能记忆可以是程序性知识，不一定依赖具体项目。

加载规则：

- 不在新会话默认加载；
- 当用户提到相关任务、工具或意图时加载；
- 只加载与当前任务最相关的少量技能；
- 技能本身应版本化，避免旧流程覆盖新流程。

### 4.4 专家记忆

专家记忆回答的是：

> “关于这个领域，已知什么？”

内容包括：

- 技术概念和领域知识；
- 架构约束；
- 重要事实和判断依据；
- 历史决策；
- 参考材料；
- 某个项目中积累的专业经验。

加载规则：

- 不在新会话默认加载；
- 根据当前话题、项目或领域触发；
- 优先加载摘要和结论，必要时再展开来源；
- 专家记忆不等于项目记忆：专家记忆可以跨项目复用，项目记忆绑定具体项目。

### 4.5 关系记忆

关系记忆回答的是：

> “我们之间经历过什么，现在处于什么关系状态？”

内容包括：

- 关系阶段和信任程度；
- 共同经历；
- 反复出现的主题；
- 仪式、称呼和默契；
- 敏感话题和边界；
- 尚未解决的约定。

关系记忆默认加载一个小型摘要，细节按需加载。它不应吞掉人格记忆的预算。

### 4.6 情景记忆

情景记忆回答的是：

> “什么时候发生过什么？”

内容包括：

- 事件；
- 对话；
- 情绪片段；
- 人物和地点；
- 与事件相关的时间线。

默认加载最近 7 到 14 天的事件摘要。更早的情景记忆由时间查询、关键词查询或叙事查询触发。

### 4.7 项目记忆

项目记忆回答的是：

> “这个项目现在是什么状态？”

内容包括：

- 项目目标；
- 任务和进度；
- 技术决策；
- 卡点；
- 代码和架构相关事实；
- 开发日记。

项目记忆属于 `work` scope。聊天模式不能直接读取项目记忆，只能读取脱敏后的 `diary` 投影。

### 4.8 结构类型

`kind` 描述记忆的结构，不等同于 category：

- `fact`：事实；
- `preference`：偏好；
- `event`：事件；
- `commitment`：承诺和未完成事项；
- `reflection`：反思和摘要；
- `state`：短期状态；
- `diary`：开发日记。

事实类记忆使用受控词表生成 `canonical_key`，例如 `preference.communication.*`、`fact.location.*`。同 scope 同键的第二次 create 必须返回 `DUPLICATE_KEY`，不能自动替代。

同一条记忆可以同时具有 category 和 kind。例如：

```text
category = skill
kind = preference
text = 用户希望代码审查先给结论，再列问题
```

```text
category = episodic
kind = event
occurred_at = 2026-12-07
text = 用户提到最近项目压力很大
```

### 4.9 首次加载顺序与 profile 配方

会话由 `session_id` 标识，不由 stdio 进程标识。`memory_session_start` 返回 `session_id`，空闲超时后失效；未携带有效 `session_id` 的工具调用自动触发一次启动包，并把结果放在 `session_bootstrap` 字段中。

人格记忆始终是第一个加载层。聊天和工作 profile 使用不同配方：

| 层 | chat profile | work profile | 预算 |
|---|---|---|---:|
| 1 | personality | personality（工作相关分段） | 600 |
| 2 | relationship 摘要 | 当前活跃项目状态 | 250 / 400 |
| 3 | 上次 chat 会话摘要 | 上次 work 会话摘要 | 350 |
| 4 | 最近 chat episodic | 最近 work episodic 与开放任务 | 500 |
| 5 | chat 开放事项 | work 开放事项 | 250 |
| 6 | 触发的 skill / expert | 触发的 skill / expert | 400 |
| 7 | 明确提到项目时的 diary | 明确提到的项目详情 | 400 |

- 会话摘要的 `derived_from` 由服务端自动填写为本会话创建和召回过的记忆，可以为空，但必须带 `conversation_id`；
- 会话摘要：`category=episodic`、`kind=reflection`、`tags` 含 `session_summary`，写入当前 profile 的私有 scope。
- 开放事项：`category=episodic`、`kind=commitment`，scope 同上。
- 人格卡按段落存储，work profile 只加载 `communication` 和 `work_style` 等与工作相关的段落。
- 配方写在 `config.toml` 的 `[session.chat]` 和 `[session.work]` 中。

### 4.10 首次读取的上下文预算

新会话首次读取记忆时使用一个小型 `memory_session_start` 启动包，而不是加载整个记忆库。

建议总预算 2000 到 3000 tokens：

| 内容 | 预算 |
|---|---:|
| personality | 600，硬上限 |
| 关系或当前项目摘要 | 250 到 400 |
| 上次会话摘要 | 350 |
| 最近 episodic | 500 |
| commitments / open loops | 250 |
| skill / expert | 400 |
| project / diary | 400 |

规则：

- 分项预算是每层上限，各层上限之和可以超过总预算；按层号顺序装填，达到总预算后跳过后续层，计入 `omitted_count`；
- personality 预算先扣除，不能被其他类别挤占，也不会因总预算不足被跳过；
- skill 和 expert 只有在第一条消息包含明确任务或主题时才加载；
- project 和 diary 只有在用户明确提到项目时才加载；
- 默认不加载 `superseded`、`archived`、`stale`、`deleted`、`purged`，也不加载未批准的 `core` 记忆；
- 启动包返回 `loaded_ids` 和 `omitted_count`，防止模型误以为已经加载全部记忆；
- 任何类别超出预算时使用 `gist_text` 或摘要替代，不截断到语义不完整；
- token 计数使用固定估算：中文按 1 字约 1 token，其他文本按 `len(text) / 4`，保证各设备一致。

## 5. 时间模型

### 5.1 四种时间

每条记忆至少区分：

| 字段 | 含义 |
|---|---|
| `occurred_at` | 事情实际发生的时间 |
| `recorded_at` | 这条记忆被记录的时间 |
| `valid_from` | 事实开始成立的时间 |
| `valid_to` | 事实失效的时间 |

另外保留：

| 字段 | 含义 |
|---|---|
| `time_precision` | `instant`、`day`、`month`、`season`、`year`、`unknown` |
| `time_phrase` | 用户原话中的时间表达，例如“上周三”“刚搬家那阵” |
| `*_ms` | 对应时间字段的 UTC 毫秒排序列，SQL 比较和排序只使用这些列 |
| `occurred_end_ms` | 低精度时间的区间终点 |

原始 RFC3339 字符串用于展示和审计；排序统一使用 UTC 毫秒。低精度时间按区间重叠查询。

### 5.2 相对时间归一化

写入时尽量把相对时间转成绝对时间，同时保留原话。

例如：

```text
用户原话：昨天晚上我开始学 Rust
记录时间：2026-12-08 10:00 +08:00
归一化 occurred_at：2026-12-07
time_precision：day
time_phrase：昨天晚上
```

如果无法确定，不要编造日期。使用 `time_precision=unknown`，并把原话保留下来。

### 5.3 线性时间与向量时间

推荐方案：

- **线性时间负责事实、顺序、有效期和同步合并；**
- **向量只负责内容相似度；**
- **时间不直接编码进向量。**

原因：

1. 向量不能可靠表达日历、间隔和先后顺序。
2. 时间查询需要精确过滤，向量无法保证结果。
3. 事实更新需要版本关系，向量无法表达“旧版本失效”。
4. 多设备同步需要确定性顺序，向量无法解决冲突。
5. 个人数据量小，显式时间字段更简单、更可检查。
6. 拟人叙事依赖事件顺序和变化过程，而不是相似片段的无序集合。

“向量理解时间”可以保留为辅助能力，例如把“人生阶段”“季节”“时间桶”作为标签，但不能作为时间的主表示。

## 6. 检索模型

不要把检索做成单一的 similarity search。

### 6.1 `timeline`

按时间顺序返回事件。

适合：

- 最近发生了什么；
- 某个月发生了什么；
- 某个项目的时间线。

### 6.2 `current`

只返回当前有效的事实和偏好。

规则：

- `valid_to_ms IS NULL OR valid_to_ms > now_ms`；
- `status = active`；
- `is_preferred = 1`；
- `pending_review = 0`；
- 同一 `canonical_key` 或 `version_root_id` 只让 `is_preferred` 版本进入默认上下文；
- 旧版本可以用于历史查询，但不能参与“我现在是什么样”的回答。

适合：

- 我现在喜欢什么；
- 我目前的工作重点是什么。

### 6.3 `keyword`（V1）

V1 不启用向量，因此检索模式为 `keyword`，基于 FTS 关键词匹配，可选时间范围和作用域。

适合：

- 我以前是不是说过类似的话；
- 查找包含某个词、项目名或标签的记忆。

“找和当前情绪相似的事件”移到启用向量后的 `semantic` 阶段。V1 的替代方案是写入时由客户端模型填写 `emotion:*` 标签，再按标签检索。

`mode=auto` 在 V1 路由到 `keyword`；`mode=semantic` 在未启用向量时返回 `MODE_UNAVAILABLE`。

### 6.4 `narrative`

围绕一个事件，返回前后时间窗口和相关事件。

适合：

- 那件事后来怎么样了；
- 这个变化是从什么时候开始的。

### 6.5 排序原则

时间检索以时间顺序为准。

keyword 检索可以混合排序：

```text
score =
  0.55 * fts_score
+ 0.20 * recency
+ 0.15 * importance
+ 0.10 * retention_score
```

其中 `fts_score` 是 bm25 在本次候选集上的 min-max 归一化结果，`recency = exp(-age_days / 30)`。权重写入 `config.toml` 的 `[ranking]`，不硬编码。

“历史回顾”类查询不能盲目使用新近度加权，否则会丢失过去的重要记忆。

## 7. 记忆生命周期

```text
对话 / 工作事件
    -> 判断是否值得记忆
    -> 提取结构化记忆
    -> 归一化时间
    -> 去重和冲突检查
    -> 追加事件
    -> 更新本地索引
    -> 检索和回忆
    -> 会话总结
    -> 周期性整合
    -> 遗忘或归档
```

### 7.1 写入原则

不是每句话都值得记忆。

优先记忆：

- 稳定偏好；
- 重要事件；
- 关系信号；
- 明确承诺；
- 重复出现的模式；
- 用户主动要求记住的内容。

默认不记忆：

- 临时寒暄；
- 无来源的模型推测；
- 一次性无关细节；
- 敏感信息，除非用户明确要求；
- 开发日记中的项目细节，除非用户在聊天中主动确认。

### 7.2 整合

整合任务可以每日或每周运行一次，负责：

- 合并重复事实；
- 建立版本链并标记被替代的记忆；
- 生成短期和长期摘要；
- 将低强度细节压缩为摘要或梗概；
- 更新用户画像快照和人格卡；
- 生成反思；
- 检测相互矛盾和并发分叉。

约束：

- 自动整合只在一台 `leader_device` 上运行；非 leader 只能手动触发；
- 所有生成内容由客户端模型产出，服务端只校验后写事件，不内置 LLM 调用；
- 梗概化、合并、反思和人格卡压缩通过 `maintenance` 模式工具完成，普通会话不暴露；
- 会话结束时写一条 `memory.reinforce`，记录本会话实际使用的记忆 ID；
- 维护任务的派生产物（梗概、反思、合并、人格卡）必须写非空的 `derived_from`，无法追踪来源的内容拒绝写入；会话摘要的 `derived_from` 由服务端自动填写，可以为空；
- 跨多条链的影响（同键并发冲突、派生记忆失效、召回统计、review 结果）由独立的第二阶段计算统一得出，保证增量合并与全量重建一致；
- `memory.archive`、`memory.gistify` 使用 `idempotency_key = sha256(event_type + target_id + as_of_date)`，重复事件只取 HLC 最小的一条；
- 整合只能生成新事件，不能修改原始事件；purge 是唯一例外，由原写入设备（设备已退役时由 leader 代为）把 payload 改写为脱敏存根，存根保留目标 ID 等结构字段。

### 7.3 版本链

记忆更新不直接覆盖旧记录，而是追加新版本，并把旧版本标记为历史版本。

```text
事实 v1：active
  -> 事实 v2 出现
  -> 事实 v1：superseded
  -> 事实 v2：active
```

规则：

- 旧版本保留在事件日志和时间线中；
- 默认检索只使用 `active` 版本；
- 旧版本只用于历史、变化和纠错查询；
- `memory.update` 用 `target_id` 指向旧版本，应用后派生 `supersedes_id`；
- 同一事实链使用 `version_root_id` 聚合；
- 事实变化同时写入 `valid_from` / `valid_to`；
- 同一链内对同一 `target_id` 的多个 update 形成分叉；
- 分叉头都是 `active`，用 `conflict=1` 标记，HLC 最大者为 `is_preferred=1`；
- 离线设备各自 create 同 scope 同 `canonical_key` 的记忆时，两条链属于同一冲突组，同样按 `conflict` / `is_preferred` 处理；
- `memory.resolve` 可以一次替代多个分叉头或同键冲突的链头，`target_ids` 是数组；被合并的版本永久保持 `superseded`，不会因合并版本后来被删除而恢复；
- `scope=core` 的新版本只有在用户批准后才替代旧版本；
- 链内状态由“按 HLC 排序后折叠”的纯函数派生，增量应用和全量重建必须得到同一结果。

更新不是遗忘。旧版本仍然可以回答“我以前是什么样”，但不会污染“我现在是谁”。

### 7.4 分级遗忘

遗忘不是二值操作。拟人感来自“记忆逐渐变得模糊”，而不是突然失忆或假装失忆。

#### 7.4.1 自然遗忘

自然遗忘降低的是可召回强度和分辨率，不是立即删除原始记录。

- 原始对话逐渐不进入默认上下文；
- 细节逐渐被摘要替代；
- 摘要进一步变成梗概；
- 重要、情绪强烈、被反复回忆或用户置顶的记忆衰减更慢；
- 每次会话实际使用的记忆通过 `memory.reinforce` 增加权重；
- 低强度记忆进入 `archived`，默认不召回。

梗概化后：

- 梗概化以整条版本链为单位，链内所有版本一起降级，避免通过历史版本取回细节；
- 派生自该链的反思和摘要变为 `stale`，重新生成，避免派生内容保留细节；
- 归档只作用于已梗概化的记忆；
- FTS 只索引 `gist_text`，不再索引原文；
- 所有 MCP 工具对 `fidelity != full` 的记忆只返回 `gist_text`；
- `include_archived` 和历史查询都不能取回原文；
- 原文只保留为用户审计数据，只能通过本地 CLI `steelhead show --raw <id>` 查看，不经过模型；
- 用户执行 `steelhead restore <id>` 时写入 `memory.restore`，把 `fidelity` 恢复为 `full`。restore 只存在于本地 CLI，不是 MCP 工具；这是用户主动提醒模型，不是模型自己想起来。

模型能访问的只有摘要或梗概；原文作为用户审计数据保留，模型无法取回。

#### 7.4.2 明确遗忘

当用户说“忘掉这件事”“删除这条记忆”时，执行真正删除。

- 默认作用于整条版本链：`granularity=chain`；如果这条链通过 `memory.resolve` 合并过其他链，被合并的链一起删除；
- 需要只删除某个错误版本时，显式使用 `granularity=version`；
- 所有 `derived_from` 含被删来源的派生记忆标记为 `stale`，从默认召回中排除并进入重新生成队列；
- 来源全部被删且无法重新生成的派生记忆一并 `deleted`；
- `profile.md` 和人格卡立即触发重新生成；
- 写入 tombstone，并在受管副本中移除全文和向量索引；
- 清理正文需要每台注册设备确认。

物理清理流程：

```text
用户执行 steelhead purge <forget_event_id>，显式确认不可逆
  -> 本机写 memory.purge_request
  -> 每台活跃设备把本机写过的受影响事件正文替换为脱敏存根
  -> 已退役设备写过的事件由 leader 代为替换
  -> 清除本机 index、quarantine、logs、backups 中的对应正文
  -> 每台设备写 memory.purge_ack（代写时注明 proxy）
  -> purge 涉及的每台设备都有 ack 后，状态变为 purged
```

Steelhead 只保证在受管副本中清除正文。以下位置不受控制，必须由用户自行处理：

- Git 历史需要 `git filter-repo` 改写并强推；
- Syncthing File Versioning 的 `.stversions/` 需要清理；
- 用户自行制作的离线备份。

这是隐私和信任问题，不能只做提示词层面的“假装忘记”。

#### 7.4.3 假遗忘

不建议使用假遗忘。

假遗忘是指系统仍然保存并能访问某条记忆，却故意对用户说“我不记得”。它会带来：

- 行为不一致；
- 被摘要、向量或关联记忆泄露；
- 用户信任受损；
- 情绪操控和依赖风险；
- 无法审计的记忆使用。

状态表：

| 状态 | 含义 | 默认召回 | MCP 历史查询 |
|---|---|---|---|
| `active` | 当前有效 | 是 | 是 |
| `superseded` | 已被新版本替代 | 否 | 是 |
| `archived` | 自然衰减 | 否 | `include_archived=true` 时返回 gist |
| `stale` | 来源变化，待重新生成 | 否 | 否 |
| `deleted` | 用户明确遗忘 | 否 | 否 |
| `purged` | 正文已从受管副本清除 | 否 | 否 |

`fidelity != full` 的记忆在所有 MCP 路径上只返回 `gist_text`。

一句话：

> **像人一样遗忘，是记忆变模糊；不是明明记得却假装忘记。**

## 8. MCP 概念接口

所有读写工具都携带 `session_id`。未携带或无效时，服务端自动执行一次 `memory_session_start`，把启动包放在 `session_bootstrap` 字段中，并保证人格层在返回结果之前已加载。

核心工具：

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

工具规则：

- 不提供通用 `sql_query`、`read_file`、`shell`；
- `mode=semantic` 在未启用向量时返回 `MODE_UNAVAILABLE`，V1 使用 `keyword`；
- `fidelity != full` 的记忆在所有 MCP 路径上只返回 `gist_text`；
- `memory_forget` 默认删除整条版本链，并级联标记派生记忆；
- restore、purge、review 只通过本地 CLI 执行，不暴露给模型；
- 写 `core` 必须带 `user_confirmed=true`，并在用户执行 `steelhead review` 批准后才生效，不会因时间到期自动生效；
- 每个 MCP 客户端配置一个 profile，profile 只由进程启动参数决定，工具参数中没有 profile；
- chat profile 只能访问 `core`、`chat` 和只读 `diary`；
- work profile 只能访问 `core`、`work` 和可写 `diary`；
- maintenance 工具只在 `--maintenance` 模式暴露，且按 profile 隔离。

## 9. 聊天与工作模式

### 9.1 聊天模式

聊天模式关注：

- 用户的长期偏好和边界；
- 关系和情绪连续性；
- 个人事件；
- 未完成话题；
- 按需读取工作日记投影。

聊天模式不能读取工作任务、代码和私有笔记。

### 9.2 工作模式

工作模式关注：

- 项目状态；
- 技术决策；
- 任务和卡点；
- 代码相关记忆；
- 开发日记。

工作模式不能读取聊天记忆。

### 9.3 开发日记桥

开发日记有两个入口：MCP `diary_publish` 和 CLI `steelhead diary publish <file>`。两者共用同一条校验、脱敏和字段白名单管线，从工作模式单向流入聊天模式：

```text
work diary
  -> schema 校验
  -> 脱敏
  -> 字段白名单
  -> diary scope
  -> 聊天只读
```

建议只投影：

- 项目别名；
- 日期；
- 标题；
- 摘要；
- 关键决策；
- 卡点；
- 下一步；
- 标签。

默认不投影代码、diff、完整路径、账号、密钥和客户敏感信息。

聊天读取日记后，不能自动生成私人记忆。只有在聊天中继续讨论并由用户确认后，才允许写入 `chat` scope。

## 10. 多设备同步概念

不直接同步 SQLite 文件。

推荐模型：

```text
events/
  windows-desktop/
    2026-12.jsonl
  macbook/
    2026-12.jsonl
  linux/
    2026-12.jsonl
```

每个设备只写自己的目录和月份文件，整个 `events/` 目录通过 Syncthing、Git 或其他文件同步工具同步。

合并原则：

1. 每条事件有唯一 ID；
2. 每条事件有设备 ID 和本地序号；
3. 每条事件有可排序的逻辑时钟；
4. 更新通过新事件替代旧事件；
5. 删除通过 tombstone 事件表达；
6. 每台设备在本地重建 SQLite 索引；
7. 状态派生分两阶段：链内按 HLC 局部重放，跨链影响统一重新计算；增量结果必须等于按 HLC 全量重建；
8. 新设备写 `device.register`，停用设备写 `device.retire`；停用前先处理完待执行的 purge；
9. `device_seq` 取本设备所有月份文件中的最大值，不单独持久化；
10. 恢复设备身份默认生成新 `device_id`，只有显式复用且确认旧设备停用时才复用原 ID。

物理清理由每台设备清除自己写过的正文并写 `memory.purge_ack`；已退役设备的文件由 leader 代为清除。Steelhead 不自动改写 Git 历史、Syncthing 历史版本或用户自行制作的备份。

## 11. 用户可见体验

即使后端很小，用户也应该能看见记忆：

- 时间线视图；
- 记忆详情；
- 记忆类别标签（人格、关系、情景、技能、专家、项目）；
- 人格卡和当前关系摘要；
- 每条记忆的来源和时间；
- 当前版本与历史版本；
- 记忆分辨率和归档状态；
- “为什么想起这条”；
- 修改、置顶、归档、忘记；
- 聊天和工作模式明显区分；
- 读取工作日记时显示来源标识。

用户不需要理解向量或事件溯源，但必须能检查系统记住了什么。

## 12. 边界与非目标

第一版明确不做：

- 多用户；
- 团队共享；
- 企业权限；
- 大规模知识图谱；
- 自动爬取所有文件；
- 自动把所有聊天写入长期记忆；
- 让模型自由访问本地文件系统；
- 用向量代替时间线；
- 让聊天模式读取工作代码库。

## 13. 成功标准

第一版达到以下标准即可：

1. 能记住少量但真正重要的个人信息。
2. 能按时间回答“最近发生了什么”。
3. 能区分当前有效和已经变化的事实。
4. 多台设备离线写入后可以合并。
5. 聊天模式无法读取工作记忆库。
6. 聊天只能读取开发日记投影。
7. 删除操作能从检索结果中生效。
8. 所有记忆都能追溯来源。
9. 删除 SQLite 索引后可以从事件日志重建。
10. 事实更新保留版本链，默认只让新版本生效。
11. 自然遗忘通过摘要化和梗概化降低召回，而不是随机删除。
12. 明确遗忘执行真删除，不用假遗忘欺骗用户。
13. 系统可以在一台普通电脑上以单进程运行。
14. 任何一次记忆返回之前，本会话已加载人格记忆。
15. 技能记忆和专家记忆只在对应任务或主题出现时加载。
16. 新会话启动包不超过配置的 token 预算，并返回已加载和省略数量。
17. 非法 scope × category 组合被拒绝，且不产生事件。
18. forget 默认作用于整条版本链，并级联处理派生记忆。
19. 梗概化后 MCP 无法返回原文，用户可通过本地 CLI 审计和 restore。
20. 增量合并与全量重建得到一致的记忆状态。
21. 时间排序使用 UTC 毫秒列，低精度时间按区间重叠查询。
22. 中文 FTS 使用服务端构造的安全查询，不直接接受原始 MATCH 表达式。
23. 未调用 session_start 时，首次 recall 自动返回含人格层的 session_bootstrap。
24. work 写 core 受组合和确认限制；所有 core 写入（含人格卡）只在用户批准后生效，未批准或被拒绝的新版本不影响已批准的旧版本。
25. V1 不启用向量时 semantic 返回 MODE_UNAVAILABLE。
26. 脱敏规则能命中真实密钥值，且不误伤普通“token 预算”文本。
27. 梗概化后，`memory_history` 和派生记忆也无法返回原文细节。
28. purge 后重建索引无 pending；已退役设备写过的正文也能被清除。
29. 目标尚未到达的事件持久化保存，进程重启后不丢失，目标到达后自动生效。
30. 同机 chat 和 work 进程并发写入时 `device_seq` 不重复，也不被误判为多机复用 device_id。
