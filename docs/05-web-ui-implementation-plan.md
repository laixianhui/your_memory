# Steelhead Web 管理台实现计划

- 状态：Draft v0.1
- 日期：2026-12-09
- 分支：`feat/web-admin`（基于 `dev`）
- 设计依据：`docs/04-web-ui-design.md`
- 架构依据：`AGENTS.md`、`docs/01-design.md`、`docs/02-technical-implementation.md`

## 1. 目标与范围

实现一个**由人操作的本地 Web 管理台**，覆盖 `docs/04-web-ui-design.md` 中的 P0 与 P1 页面：

- P0：登录、仪表盘、记忆列表、记忆详情、待审批；
- P1：日记投影、维护任务、备份、体检、事件审计。

同时实现设计文档要求的写操作：

- 审批 approve / reject；
- archive、gistify、restore、forget、purge；
- 原文显式揭示；
- 立即备份、重新体检、失败维护任务重新排队。

**不做**：

- 聊天界面、模型输入框、模型工具面板；
- 在 Web 内创建或编辑记忆正文；
- 在 Web 内生成人格卡 / 反思 / 摘要；
- 在 Web 内执行数据库恢复；
- 多用户、权限体系、云端账号；
- 批量删除。

## 2. 架构与进程模型

```text
浏览器 / 手机
      │ 127.0.0.1 或 Tailscale HTTPS
      ▼
/admin 管理台（Starlette + Jinja2）
      │ 独立 Admin Token + 签名 Cookie 会话 + CSRF
      ▼
AdminService
      ▼
Store / memory_events / SQLite（与 MCP 同一个库）

模型 ── MCP ──> /mcp、/mcp/work、/mcp/maintenance/chat
```

关键决策：

- 管理台与 MCP **同进程**运行：`steelhead-mcp --transport http` 在 `[admin].enabled=true` 时把管理台挂到 `/admin`；
- 不新增第二个权威写者；
- 管理台**不复用** chat/work 的 Bearer Token，使用独立 `STEELHEAD_ADMIN_TOKEN`；
- 每次请求创建一个 `Store` 连接，请求结束关闭，避免跨请求共享连接；
- 管理台不经过 `MemoryService`：它是本地治理入口，不受 chat/work profile 限制，但所有写操作仍然只通过 `Store` 的事件接口落库。

## 3. 目录结构

```text
src/steelhead/
├── admin/
│   ├── __init__.py
│   ├── security.py      # token 常量时间比较、会话/CSRF、Host 校验、错误→HTTP 映射
│   ├── service.py       # AdminService：只读查询 + 写操作 + 保护策略
│   ├── labels.py        # 英文枚举值 → 中文展示标签
│   ├── app.py           # Starlette 应用与路由
│   ├── templates/       # Jinja2 模板（自动转义）
│   │   ├── base.html
│   │   ├── login.html
│   │   ├── dashboard.html
│   │   ├── memories.html
│   │   ├── memory_detail.html
│   │   ├── reviews.html
│   │   ├── review_detail.html
│   │   ├── diary.html
│   │   ├── maintenance.html
│   │   ├── backups.html
│   │   ├── doctor.html
│   │   ├── events.html
│   │   ├── _macros.html # badge、内容占位、分页控件
│   │   └── error.html
│   └── static/
│       ├── admin.css    # 本地 CSS，无 CDN、无远程字体
│       └── admin.js     # 自定义下拉、原文揭示、确认弹窗、每页条数跳转
```

`Store` 侧只新增一个方法：`requeue_task(task_id)`。

## 4. 配置契约

`config.toml` 新增：

```toml
[admin]
enabled = false
base_path = "/admin"
token_env = "STEELHEAD_ADMIN_TOKEN"
session_ttl_minutes = 720
cookie_secure = false
page_size = 25
```

`Settings` 新增字段：`admin_enabled`、`admin_base_path`、`admin_token_env`、`admin_session_ttl_minutes`、`admin_cookie_secure`、`admin_page_size`。

启动规则：

- `enabled=false`：不挂载 `/admin`；
- `enabled=true` 且 token 环境变量缺失：启动失败（`VALIDATION_ERROR`），不做匿名降级；
- token 与任一 MCP 路由 token 相同：启动失败，避免权限混用。

## 5. 数据契约

### 5.1 只读

`AdminService` 方法与返回：

| 方法 | 返回 |
|---|---|
| `dashboard()` | 状态计数、待处理事项、最近记忆、最近事件、系统状态、缓存的 doctor 摘要、备份摘要、维护任务计数 |
| `list_memories(...)` | `{items, total, page, page_size, filters}` |
| `memory_detail(item_id)` | `{item, chain, events, sources, derived, actions, protections}` |
| `reveal_raw(item_id)` | `{item_id, text, fidelity}` |
| `pending_reviews()` | `[{candidate, parent, waiting_hours}]` |
| `review_detail(item_id)` | `{candidate, parent, evidence}` |
| `diary_entries(...)` | `{items, total, page, page_size}`，含结构化 frontmatter 字段 |
| `maintenance_tasks(status)` | `{tasks, counts}` |
| `backups()` | `{files, key_present, encrypted_default, dir, retain, latest_at}` |
| `doctor()` | 缓存报告 + 运行时间 |
| `events(...)` | `{items, total, page, page_size}` |

列表统一分页：`page`（从 1 开始）+ `page_size`（默认取配置，上限 100）。

记忆列表过滤参数：`query`、`scope`、`category`、`status`、`fidelity`、`include_archived`、`start_ms`、`end_ms`、`sort`（`recent` / `importance` / `updated`）。

列表与详情默认返回**遮蔽后的内容**：`fidelity != full` 时 `text` 为 `None`，只给 `gist_text`。原文只通过 `reveal_raw` 返回。

### 5.2 写操作

| 方法 | 前置校验 | 落库方式 |
|---|---|---|
| `approve(item_id, reason)` | 目标必须 `pending` | `Store.review(approve=True)` |
| `reject(item_id, reason)` | 目标必须 `pending`，`reason` 必填 | `Store.review(approve=False)` |
| `archive(item_id, as_of, force)` | 目标必须 `active`；受保护需 `force` | `Store.archive` |
| `gistify(item_id, gist_text, fidelity, gist_by_item_id, force)` | 状态不在 `pending/rejected/deleted/purged`；人格卡需 `force` | `Store.gistify` |
| `restore(item_id, reason)` | 链内存在 `fidelity != full` 的版本 | `Store.restore` |
| `forget(item_id, granularity, reason)` | 状态不在 `deleted/purged` | `Store.forget` |
| `purge(item_id, confirm_text, reason)` | 整链 `deleted`；`confirm_text` 必须等于 `PURGE` 或 `item_id` | `Store.purge` |
| `create_backup()` | 启用加密时密钥必须存在 | `backup.create_backup` + `prune_backups` |
| `requeue_task(task_id)` | 任务状态必须是 `failed` | `Store.requeue_task` |
| `run_doctor()` | 无 | `Store.doctor()`，结果写入 `meta` 缓存 |

所有写操作返回 `{ok, action, item_id, event_id, event_seq, message}`，供页面 toast 与审计链接使用。

## 6. 保护策略

| 条件 | archive | gistify | forget | purge |
|---|---|---|---|---|
| `status=active` | 允许 | 允许 | 允许 | 拒绝 |
| `status=archived` | 409 | 允许 | 允许 | 拒绝 |
| `status=superseded` | 409 | 允许（整链） | 允许 | 拒绝 |
| `status=pending` | 409 | 409 | 拒绝 | 拒绝 |
| `status=rejected` | 409 | 409 | 允许 | 拒绝 |
| `status=stale` | 409 | 允许 | 允许 | 拒绝 |
| `status=deleted` | 409 | 409 | 409 | 允许 |
| `status=purged` | 409 | 409 | 409 | 409 |
| `pinned=1` | 需 `force` | 允许 | 允许 | — |
| `category=personality` | 需 `force` | 需 `force` | 允许 | — |
| `importance >= 0.8` | 需 `force` | 允许 | 允许 | — |

高重要性阈值 `0.8` 与保护判定集中在 `AdminService._protections()`，页面与接口共用同一套结果。

## 7. 路由表

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/admin/login` | 登录页 |
| POST | `/admin/login` | 校验 token，建立会话 |
| POST | `/admin/logout` | 退出登录 |
| GET | `/admin` | 仪表盘 |
| GET | `/admin/memories` | 记忆列表 |
| GET | `/admin/memories/{item_id}` | 记忆详情 |
| POST | `/admin/memories/{item_id}/archive` | 归档 |
| POST | `/admin/memories/{item_id}/gistify` | 梗概化 |
| POST | `/admin/memories/{item_id}/restore` | 恢复原文 |
| POST | `/admin/memories/{item_id}/forget` | 明确遗忘 |
| POST | `/admin/memories/{item_id}/purge` | 物理清理（二次确认） |
| POST | `/admin/memories/{item_id}/reveal` | 返回原文 JSON |
| GET | `/admin/reviews` | 待审批列表 |
| GET | `/admin/reviews/{item_id}` | 审批对比 |
| POST | `/admin/reviews/{item_id}/approve` | 批准 |
| POST | `/admin/reviews/{item_id}/reject` | 拒绝 |
| GET | `/admin/diary` | 日记投影 |
| GET | `/admin/maintenance` | 维护任务 |
| POST | `/admin/maintenance/{task_id}/requeue` | 失败任务重新排队 |
| GET | `/admin/backups` | 备份 |
| POST | `/admin/backups/create` | 立即备份 |
| GET | `/admin/doctor` | 体检 |
| POST | `/admin/doctor/run` | 重新运行体检 |
| GET | `/admin/events` | 事件审计 |
| GET | `/admin/static/*` | 本地 CSS / JS |

写操作全部使用 POST + PRG（Post/Redirect/Get），结果通过会话 flash 展示。

## 8. 安全设计

- 独立 `STEELHEAD_ADMIN_TOKEN`，常量时间比较（`hmac.compare_digest`）；
- 会话使用 `itsdangerous` 签名 Cookie：`HttpOnly`、`SameSite=Strict`、可选 `Secure`；
- 签名密钥由 Admin Token 派生（`sha256("steelhead-admin:" + token)`），不引入第二个密钥；
- 所有 POST 校验 CSRF token，token 存于会话，表单隐藏字段携带；
- 所有记忆文本经 Jinja2 自动转义，不渲染原始 HTML；
- 原文不进入初始 DOM：页面只渲染遮蔽内容，点击后经确认弹窗再 POST 拉取；
- 事件审计同样遮蔽：`fidelity != full` 的记忆，其事件 payload 与摘要中的 `text` 一律替换为占位符；
- Host 头校验复用 `server.allowed_hosts`，防止 DNS rebinding；
- purge 要求输入确认文本，并在页面明示 Steelhead 之外的数据需用户自行清理；
- 不提供任意 SQL、文件读取或 shell；
- 管理台不改变 MCP 工具集合，模型无法通过 Web 获得额外权限。

## 9. 错误码与 HTTP 映射

| 错误码 | HTTP |
|---|---|
| `VALIDATION_ERROR` | 422 |
| `INVALID_STATE` / `DUPLICATE_KEY` / `STALE_WRITE` / `POLICY_PROTECTED` | 409 |
| `NOT_FOUND` / `INVALID_TARGET` | 404 |
| `SCOPE_FORBIDDEN` / `PROFILE_MISMATCH` | 403 |
| `DATABASE_INTEGRITY` | 500 |
| 其他 | 500 |

新增错误码 `POLICY_PROTECTED`（`errors.py`）。

GET 页面错误渲染 `error.html`；POST 写操作错误写入 flash 并重定向回来源页。

## 10. 模板与静态资源

- Jinja2 `Environment(autoescape=True)`，模板目录随包分发；
- 基础布局：左侧 240px 导航 + 顶栏 + 内容区，移动端抽屉；
- 设计 token 直接取自 `docs/04-web-ui-design.md`（纸色背景、青绿主色、琥珀待审批、红色危险）；
- 状态一律“文字 badge + 颜色”，不只靠颜色；
- 无外部 CDN、无远程字体，使用系统字体栈；
- 原生 HTML 表单 + 少量 JS（原文揭示、确认弹窗、复制 ID）。

界面约定：

- **中文展示**：`admin/labels.py` 把 scope / category / kind / status / fidelity / 事件类型 / 任务类型与状态 / 字段名统一映射为中文，注册为 Jinja 全局函数；数据库与查询参数仍用英文枚举值，未知值原样回显；
- **自定义下拉**：原生 `<select>` 保留在 DOM 中承担表单提交与无 JS 回退，视觉上由 `button.select-trigger` + `ul.select-list`（`role="listbox"`）替代，弹层同样可样式化，并支持方向键 / Enter / Space / Esc 与点击外部关闭；
- **列表分页**：记忆、日记、事件列表顶部与底部都渲染分页控件（上一页 / 页码 / 下一页 / 第 x / y 页 / 每页条数），`page_size` 由查询参数传入，取值 25 / 50 / 100；
- **无正文占位**：`status=purged` 的条目不显示保真度 badge，而是显示“无正文”，内容列显示“（正文已物理清理）”。

## 11. 阶段与提交

| 阶段 | 内容 | 提交 |
|---|---|---|
| 1 | 依赖、配置、错误码、`Store.requeue_task`、`admin` 包骨架、鉴权/CSRF/Host、与 MCP 同进程挂载 | `feat: add web admin console` |
| 2 | 只读页面与模板/CSS：仪表盘、列表、详情、审批、日记、维护、备份、体检、事件 | 同上 |
| 3 | 写操作与保护策略、原文揭示、备份/体检/重新排队 | 同上 |
| 4 | 测试、文档、验收 | `test: cover web admin flows` + `docs: document web admin usage` |

阶段 1–3 在同一次实现中完成，为保证每个提交都能独立导入运行，合并为一次提交。

## 12. 测试计划

`tests/test_admin.py`：

- 未登录访问 `/admin` 重定向到登录页；
- 错误 token 登录失败；正确 token 建立会话；
- 写操作缺少 CSRF token 返回 403；
- 非法 Host 返回 403；
- 记忆列表按 scope / status / fidelity / 关键词 / 归档开关过滤与分页；
- 详情返回版本链、事件、派生关系，且 `fidelity != full` 时不返回原文；
- 原文揭示需登录 + CSRF，且初始 HTML 不含原文；
- 审批 approve / reject 状态流转，reject 缺少原因抛 `VALIDATION_ERROR`；
- archive：非 active 抛 `INVALID_STATE`；pinned / personality / 高重要性缺 `force` 抛 `POLICY_PROTECTED`；
- gistify：整链生效、FTS 只索引 gist、人格卡需 `force`；
- restore 与 gistify 对称；
- forget 级联派生记忆；
- purge：确认文本错误抛 `VALIDATION_ERROR`，非 deleted 链抛 `INVALID_STATE`，成功后不可恢复原文；
- 写操作成功或失败都通过 flash 反馈（PRG），错误码在服务层断言；
- 备份列表与立即备份（使用临时目录与测试密钥）；
- 体检页面与重新运行；
- 失败维护任务重新排队；
- 事件审计过滤与 purged 存根展示；
- 启用管理台但缺少 token 时启动失败。

## 13. 验收标准

- `uv run pytest` 全绿；
- `steelhead-mcp --transport http` 启动后 `/admin/login` 可访问，MCP 路由行为不变；
- 关闭 `[admin].enabled` 时不暴露任何管理路由；
- 设计文档 P0/P1 页面全部可访问；
- 所有危险操作在确认前展示影响说明，purge 需输入确认文本；
- 原文默认不可见，仅显式揭示后可见；
- 所有写操作在 `memory_events` 中留下事件。

## 14. 非目标与后续

后续可做（不在本次范围）：

- Web 内数据库恢复流程；
- 记忆正文的在线编辑；
- 审批的批量操作；
- 审计日志导出与轮转；
- 请求限流与指标监控。
