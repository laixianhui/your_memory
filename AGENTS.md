# AGENTS.md

本文件是本仓库的项目级协作约定，供后续参与开发的人或 AI Agent 使用。

## 1. 项目定位

Steelhead 是一个**只给单人使用**的个人记忆框架：

- 不是多用户产品；
- 不是大型记忆平台；
- 不追求分布式能力；
- 目标是用尽可能小的实现，让 AI 在聊天和工作中“记得住、分得清、忘得掉”。

核心形态：

```text
桌面 / 笔记本 / 手机
        │
        │ MCP over stdio 或 Tailscale HTTPS
        ▼
单实例 Steelhead MCP Server
        │
        └── SQLite（事件日志 + 可重建物化视图）
```

## 2. 当前阶段

Milestone 0–4 的首版实现已完成：

- Python 3.12 项目骨架与 SQLite migration；
- 事件追加、物化、版本链、core 审批；
- gistify / restore / forget / purge / 原地 rebuild；
- FTS5 中文关键词检索与单字 LIKE 回退；
- MCP stdio/HTTP，按路由和 Token 隔离 profile；
- 会话启动包、人格优先加载、chat/work 隔离；
- 维护任务队列、人格卡与反思；
- 开发日记解析、脱敏与可见性；
- Fernet 加密备份与恢复；
- 可选向量存储和 `mode=semantic`（默认关闭）；
- 人工使用的 Web 管理台（默认关闭，与 MCP HTTP 同进程挂载）。

尚未自动化或需要环境操作：

- 实际 Tailscale / systemd / NSSM 部署；
- 真实 bge-m3 模型下载与向量质量评估；
- 管理台的长期可用性验证（真实浏览器、真实数据）；
- 长期性能基准和真实使用数据调优。

- 已有文档：
  - `docs/01-design.md`：概念与结构；
  - `docs/02-technical-implementation.md`：技术落地方案；
  - `docs/steelhead.md`：Mermaid 架构图；
  - `docs/04-web-ui-design.md`：Web 管理台设计稿 brief；
  - `docs/05-web-ui-implementation-plan.md`：Web 管理台实现计划；
  - `docs/03-remediation.md`：历史评审整改记录，基于早期分布式方案，**不是当前规格**；
  - `TIP.md`：实施期间的小改动记录。
- 当前主分支：`dev`。
- `feat/web-admin`（Web 管理台实现）已合并回 `dev`。
- 下一步：真实数据试用、性能调优、部署验证。

## 3. 文档优先级

发生冲突时，按以下顺序判断：

1. `AGENTS.md`：协作方式与架构红线；
2. `docs/01-design.md`：概念、边界、产品行为；
3. `docs/02-technical-implementation.md`：数据结构、事务和实现规则；
4. `docs/steelhead.md`：图示，仅辅助理解；
5. `TIP.md`：待修正事项，最终合并回 01/02；
6. `docs/03-remediation.md`：历史材料，不作为实现依据。

**不要**因为 `03-remediation.md` 提到 P2P、HLC、设备注册、leader 选举、跨设备 purge ack，就把这些机制重新加回来。

## 4. 架构红线

### 4.1 单实例

- 只有一个权威 MCP Server；
- 多设备通过 stdio 或 Tailscale 访问同一实例；
- 不实现多主写入、P2P 文件同步、HLC、`device_id`、`device_seq`；
- 服务器不可达时返回 `SERVER_UNAVAILABLE`，不本地写入；
- 不为了低频离线场景引入分布式复杂度。

### 4.2 事件是事实来源

- `memory_events` 追加写入，是唯一事实来源；
- `memory_items`、`memory_fts`、`memory_derivations` 都是可重建物化视图；
- 事件与物化视图必须在同一个 SQLite 事务里更新；
- 写事务使用 `BEGIN IMMEDIATE`；
- 重建使用原库内 `BEGIN EXCLUSIVE`，禁止对运行中的数据库做 `os.replace`。

### 4.3 状态唯一判定源

- `memory_items.status` 是唯一状态判定源；
- **不创建、不读取 `pending_review` 列**；
- 状态集合：`active / pending / rejected / superseded / archived / stale / deleted / purged`；
- 审批拒绝一律写 `rejected`，不要写 `deleted`；
- `deleted` 只由 `memory.forget` 产生；
- `purged` 只由本地人工操作产生（CLI `steelhead purge` 或 Web 管理台）。

### 4.4 core 审批

- 写 `core` 必须带 `user_confirmed=true` 和 `confirmation_message_id`；
- 新 core 候选进入 `pending`，旧批准版本保持 `active`；
- 只有人工 `memory.review approve` 后，新版本才 `active`，父版本才 `superseded`；
- `memory.review reject` 后，新版本 `rejected`，父版本继续 `active`；
- `core_review_delay_hours` 只用于提醒，不自动批准；
- 同一版本链最多只有一个 `pending` 候选；生成新候选时自动拒绝旧草稿。

### 4.5 分级遗忘

- `memory.gistify` 默认作用于整条 `version_root_id`；
- `memory.restore` 默认也作用于整条链，保持对称；
- `fidelity != full` 时，MCP 与普通查询只能返回 `gist_text`；
- 原文只能通过本地人工审计查看（CLI `steelhead show --raw` 或 Web 管理台的显式揭示）；
- 不做“假遗忘”：MCP 不可达是分辨率降级，物理清理必须走 `memory.purge`；
- 人格卡不参与自动 gistify，不自动归档。

### 4.6 聊天 / 工作隔离

- chat profile 可读：`core`、`chat`、只读 `diary`；
- work profile 可读：`core`、`work`、`diary`；
- chat 不能读 work 记忆；work 不能读 chat 记忆；
- Profile 由启动参数或 HTTP 路由/Token 绑定，**不能由模型传参决定**；
- `memory_session_start` 不接受 `profile` 参数；
- HTTP 模式下每个路由使用独立 Token，不能共用一个泛化 Token。

## 5. 项目结构规划

实现时按以下结构落地，避免把所有逻辑塞进一个文件：

```text
steelhead/
├── AGENTS.md
├── README.md
├── TIP.md
├── pyproject.toml
├── docs/
│   ├── 01-design.md
│   ├── 02-technical-implementation.md
│   ├── 03-remediation.md
│   └── steelhead.md
├── src/
│   └── steelhead/
│       ├── __init__.py
│       ├── config.py          # TOML、路径、profile/route/token 配置
│       ├── errors.py          # 稳定错误码与异常类型
│       ├── taxonomy.py        # scope × category × kind 矩阵
│       ├── timeutil.py        # RFC3339、UTC 毫秒、相对时间
│       ├── models.py          # 事件 payload 与 type 常量
│       ├── ids.py             # UUIDv7
│       ├── tokens.py          # 中文 token 预算
│       ├── migrations/        # 001 schema、002 policy、003 vector
│       ├── db.py              # 连接、迁移、WAL、备份
│       ├── fts.py             # jieba 分词、安全 MATCH、LIKE 回退
│       ├── store.py           # 事件追加、物化、重建、doctor
│       ├── backup.py          # Fernet 加密备份/恢复
│       ├── snapshot.py        # profile.md 派生快照
│       ├── service.py         # 会话、召回、启动包、维护
│       ├── redaction.py       # 日记脱敏
│       ├── diary.py           # frontmatter 解析
│       ├── vector.py          # 可选向量与 semantic
│       ├── mcp_server.py      # MCPServer stdio/HTTP、路由与 Token
│       ├── cli.py             # 本地维护 CLI
│       └── admin/             # 人工 Web 管理台
│           ├── __init__.py    # create_admin_app
│           ├── app.py         # Starlette 路由、鉴权、CSRF、PRG
│           ├── service.py     # 管理台读模型与治理动作
│           ├── security.py    # token 比较、会话、CSRF、Host、错误映射
│           ├── labels.py      # 英文枚举值到中文展示标签
│           ├── templates/     # Jinja2 页面
│           └── static/        # 本地 CSS / JS
├── tests/
│   ├── conftest.py
│   ├── test_taxonomy.py
│   ├── test_timeutil.py
│   ├── test_store_versions.py
│   ├── test_store_review.py
│   ├── test_gist_restore.py
│   ├── test_purge_rebuild.py
│   ├── test_fts.py
│   ├── test_backup_doctor.py
│   └── test_isolation.py      # M1 起
└── scripts/
    ├── dev.sh                 # Git Bash 开发入口
    └── smoke.sh               # 初始化 + 写入 + 重建冒烟测试
```

### 5.1 模块职责

| 模块 | 职责 | 不负责 |
|---|---|---|
| `config.py` | 读取 TOML、解析路径、校验 token 路由 | 业务规则 |
| `taxonomy.py` | 分类合法矩阵、core 确认规则 | 数据库访问 |
| `timeutil.py` | 时间解析、毫秒换算、区间 | 时区配置来源 |
| `models.py` | 事件 payload 与工具参数校验 | 事务 |
| `db.py` | 连接、迁移、备份、完整性检查 | 事件语义 |
| `fts.py` | 分词、查询构造、LIKE 转义 | scope/status 过滤 |
| `store.py` | 追加事件、应用事件、重建、doctor | MCP 协议 |
| `service.py` | 会话、启动包、profile 配方、召回排序、维护 | SQLite 细节 |
| `backup.py` | Fernet 加密备份与恢复 | 事件语义 |
| `snapshot.py` | `profile.md` 派生快照 | 人格审批 |
| `redaction.py` | 日记值模式与结构模式脱敏 | 日记解析 |
| `diary.py` | frontmatter 与 Markdown 日记解析 | 可见性策略 |
| `vector.py` | 可选 embedding 与 semantic 召回 | 时间主模型 |
| `mcp_server.py` | 协议、路由、Token、工具白名单 | 记忆规则 |
| `cli.py` | review/show/restore/forget/purge/rebuild/doctor/backup | 模型可调用工具 |
| `admin/app.py` | 管理台路由、登录会话、CSRF、PRG、静态资源 | 记忆规则 |
| `admin/service.py` | 管理台读模型、治理动作与保护策略 | HTTP 协议 |
| `admin/security.py` | token 常量时间比较、会话/CSRF、Host 校验、错误映射 | 业务规则 |
| `admin/labels.py` | 英文枚举值到中文展示标签的映射 | 数据库访问 |

### 5.2 依赖方向

```text
cli.py ─────────────┐
admin/ ─────────────┤
mcp_server.py ──> service.py ──> store.py ──> db.py
                                   │
                                   ├── taxonomy.py
                                   ├── timeutil.py
                                   ├── models.py
                                   └── fts.py
```

禁止反向依赖：

- `store.py` 不导入 `mcp_server.py`；
- `taxonomy.py` 不导入数据库；
- `cli.py` 与 `mcp_server.py` 共用 `service.py`，不要复制业务规则；
- `admin/` 只依赖 `store.py`、`config.py`、`errors.py`、`backup.py`，不导入 `service.py` 或 `mcp_server.py`。

## 6. 技术栈约定

- Python 3.12+；
- SQLite 原生 `sqlite3`，不引入 ORM；
- Pydantic v2 做事件与参数校验；
- jieba 做中文分词；
- pytest 做测试；
- uv 管理依赖和虚拟环境；
- MCP SDK 在 Milestone 1 引入；
- 可选向量层在 Milestone 4 再考虑，V1 不启用。

## 7. Shell 约定（重要）

### 7.1 默认使用 Git Bash

所有命令默认通过 **Git Bash** 执行。示例：

```bash
cd /c/Users/Administrator/orca/workspaces/个人记忆库/steelhead
git status --short --branch
uv sync --extra dev
uv run pytest
```

在 Windows 上，路径使用：

- Bash 风格：`/c/Users/...`；
- Git 命令内可用正斜杠：`C:/Users/...`；
- 不要在 Bash 命令里混用 `C:\Users\...` 反斜杠路径。

### 7.2 非必要不使用 PowerShell

- 不要用 PowerShell 读写文件、移动文件、删除目录或执行 Git；
- 不要用 `cmd /c` 中转；
- 不要在一个 shell 里枚举路径、再到另一个 shell 里删除或移动；
- 只有 Git Bash 无法完成时才使用 PowerShell，并在回复中说明原因；
- 递归删除或移动前，先 `pwd` 和列出目标，确认路径位于仓库内。

### 7.3 推荐的命令写法

```bash
# 查看状态
git status --short --branch

# 跑测试
uv run pytest

# 单个测试
uv run pytest tests/test_store_review.py -q

# 初始化本地数据目录
uv run steelhead --home /c/Users/Administrator/Steelhead init

# 重建物化视图
uv run steelhead --home /c/Users/Administrator/Steelhead rebuild

# 体检
uv run steelhead --home /c/Users/Administrator/Steelhead doctor
```

注意：在 PowerShell 外层包裹 Git Bash 时，优先使用双引号包住整段 Bash 脚本、内部使用单引号，避免引号被外层 shell 吞掉。

## 8. Git 工作流

- 默认分支：`dev`；
- 功能分支：`feat/<short-name>`；
- 文档分支：`docs/<short-name>`；
- 修复分支：`fix/<short-name>`；
- 提交前必须运行测试；
- 未经明确要求不要推送；
- 未经明确要求不要改写历史、不要 force push；
- 提交信息使用英文类型前缀，正文可中文：
  - `docs: ...`
  - `feat: ...`
  - `fix: ...`
  - `test: ...`
  - `chore: ...`

推荐流程：

```bash
git status --short --branch
git diff --stat
uv run pytest
git add <paths>
git commit -m "feat: add SQLite event store"
```

## 9. 数据库与事件规则

### 9.1 事件表

- `seq` 是唯一顺序来源；
- `event_id` 使用 UUIDv7；
- `recorded_at` 是服务端 UTC 时间；
- `payload_json` 保存事件正文；
- `purged_json` 保存 purge 后的最小审计信息；
- `applied_at` 记录物化完成时间；
- 系统事件允许 `scope/category/kind` 为 NULL；
- `session_id`、`target_id` 能填则填。

### 9.2 内容事件

`memory.create`、`memory.update`、`memory.reflect`、`diary.publish` 必须：

- 有合法 scope × category × kind；
- 有 `source`；
- 有正文或可渲染内容；
- 写入 `memory_items`；
- 按 fidelity 写入 FTS；
- 有 `derived_from` 时写入 `memory_derivations`，并记录 `source_fidelity`。

### 9.3 purge 与 rebuild

`memory.purge` 会把链内原始事件的 `payload_json` 置空，并写入 `purged_json`。重建时：

- 遇到 `payload_json IS NULL` 且 `purged_json` 存在；
- 跳过 Pydantic 正文校验；
- 直接物化 `status='purged'`、`text=NULL`；
- 用事件信封的 `recorded_at` 填充 `recorded_ms`；
- `sort_ms = recorded_ms`；
- 不写 FTS；
- 不因重建恢复原文。

## 10. 测试要求

### 10.1 单元测试

至少覆盖：

- scope × category × kind 矩阵；
- core 确认与审批状态机；
- 版本链、`expected_version` 与 `STALE_WRITE`；
- 同一 core 链只允许一个 pending；
- gistify / restore 整链对称；
- forget 级联派生记忆；
- purge 后 rebuild 不恢复原文；
- 时间解析与 UTC 毫秒排序；
- FTS 特殊字符、中文分词、单字 LIKE 回退；
- 备份恢复与 doctor。

### 10.2 集成测试

Milestone 1 起补充：

- 会话启动包人格优先；
- chat/work 隔离；
- Token 与路由严格匹配；
- `fidelity != full` 时 MCP 不返回原文；
- 服务不可达返回 `SERVER_UNAVAILABLE`；
- 多客户端并发写入。

## 11. Milestone 0 完成标准

Milestone 0 只做存储内核，不做 MCP 网络层。完成标准：

- `uv sync --extra dev` 可安装；
- `steelhead init` 创建数据目录与数据库；
- schema 可幂等迁移；
- 事件追加与物化在同一事务；
- create/update/review 状态机通过测试；
- gistify/restore 整链行为通过测试；
- forget/purge/rebuild 通过测试；
- FTS 中文检索通过测试；
- `steelhead doctor` 能报告完整性、孤立 derivations、FTS 残留、重复 canonical key；
- `steelhead backup` 可在线备份并恢复到临时库；
- `uv run pytest` 全绿。

## 12. 禁止事项

- 不恢复 P2P、HLC、设备注册、跨设备 purge ack；
- 不引入消息队列、独立向量数据库或 ORM；
- 不让模型执行 SQL、读任意文件或调用 shell；
- 不把 `profile` 暴露为 MCP 工具参数；
- 不把 `memory_restore`、`memory_review`、`memory_purge` 暴露给模型；
- 不在线替换 SQLite 文件；
- 不做假遗忘；
- 不自动把开发日记写入私人记忆；
- 不默认加载 skill / expert；
- 不让人格记忆无限增长；
- 不提交密钥、Token、真实个人记忆数据或未脱敏日记；
- 不让管理台复用任何 MCP 路由 Token；
- 不让管理台绕过 `memory_events` 直接改写物化视图；
- 不把 `fidelity != full` 的原文放进管理台初始 HTML。

## 13. 文档维护

- 改行为前先改文档；
- 文档和实现不一致时，先记录到 `TIP.md`，再集中修正；
- Mermaid 图修改后用 `mermaid.ink` 或本地渲染校验；
- 文档中的代码块要可执行或明确标注伪代码；
- 不把历史评审文档当成当前规格。

## 14. 回复风格

- 默认中文；
- 先说结论，再说依据；
- 不擅自扩大范围；
- 不为了“完整”引入不必要的复杂度；
- 实现前先确认项目结构和测试计划。
