# Steelhead

一个只给自己用的、单实例的个人记忆内核。

- 设计文档：`docs/01-design.md`
- 技术文档：`docs/02-technical-implementation.md`
- 架构图：`docs/steelhead.md`
- Web 管理台设计稿 brief：`docs/04-web-ui-design.md`
- Web 管理台实现计划：`docs/05-web-ui-implementation-plan.md`
- OSS 远程备份设计：`docs/06-remote-backup-oss.md`
- Web 触发重启恢复设计：`docs/07-restore-on-restart.md`
- 协作约定：`AGENTS.md`
- 实施备忘：`TIP.md`

## 已实现

Milestone 0–4 的首版实现已经落地：

- 事件溯源存储：`memory_events`、`memory_items`、FTS5、derivations；
- 版本链、core 审批、明确遗忘、purge、原地 rebuild；
- 中文关键词检索、时间线、当前事实查询；
- MCP stdio / HTTP、按路由隔离的 Bearer Token；
- 会话启动包、人格优先加载、chat/work 隔离；
- 维护任务队列、人格卡和反思提交；
- 开发日记 frontmatter 解析、脱敏和 chat/work 可见性；
- Fernet 加密备份与恢复；
- 可选向量检索（默认关闭）；
- 人工使用的 Web 管理台（默认关闭，与 MCP 同进程挂载）。

## 开发

默认使用 Git Bash：

```bash
uv sync --python 3.12 --extra dev
uv run pytest
uv run steelhead --home /c/Users/Administrator/Steelhead init
uv run steelhead --home /c/Users/Administrator/Steelhead doctor
```

默认数据目录为 `~/Steelhead`，可用 `--home` 或 `STEELHEAD_HOME` 覆盖。

## 常用命令

```bash
# 写入 / 查询
steelhead --home ~/Steelhead remember \
  --scope chat --category episodic --kind event --text "用户喜欢简洁回答"

steelhead --home ~/Steelhead search "简洁"
steelhead --home ~/Steelhead timeline --scope chat

# core 审批
steelhead --home ~/Steelhead pending
steelhead --home ~/Steelhead review <item-id> --approve

# 遗忘与物理清理
steelhead --home ~/Steelhead forget <item-id>
steelhead --home ~/Steelhead purge <item-id> --yes

# 重建与体检
steelhead --home ~/Steelhead rebuild
steelhead --home ~/Steelhead doctor --json

# 加密备份
steelhead --home ~/Steelhead backup-keygen
steelhead --home ~/Steelhead backup
steelhead --home ~/Steelhead backup --no-upload
steelhead --home ~/Steelhead backup --check-remote
steelhead --home ~/Steelhead backup-restore <file>.enc --yes
```

## MCP

本地 stdio：

```bash
steelhead-mcp --profile chat
steelhead-mcp --profile work
steelhead-mcp --profile chat --maintenance
```

HTTP 路由和 Token 示例见 `config.example.toml` 与 `deploy/`。

## Web 管理台

管理台只给本地人类使用，与 MCP HTTP 同进程挂载在 `[admin].base_path`（默认 `/admin`），
不改变 MCP 工具集合，模型无法通过 Web 获得额外权限。

```bash
export STEELHEAD_ADMIN_TOKEN="<独立于所有 MCP 路由的 token>"
steelhead-mcp --transport http --admin
# 或在 config.toml 中设置 [admin].enabled = true
```

访问 `http://127.0.0.1:8787/admin/login`，用 Admin Token 登录。

- 页面：仪表盘、记忆列表与详情、待审批对比、日记投影、维护任务、备份、体检、事件审计；
- 界面全中文展示（枚举值在库中仍为英文），下拉为自定义 listbox 组件，列表支持页码与每页条数分页；
- 写操作：审批、归档、梗概化、恢复、遗忘、purge、重新排队、立即备份、重跑体检；
- 所有写操作走 `memory_events` 事件，POST + CSRF + PRG flash；
- 原文默认不在 HTML 中，需显式“查看原始审计文本”并通过 POST + CSRF 获取；
- purge 需要输入确认文本（`PURGE` 或完整 item ID）。

## 向量

默认关闭。需要时：

```bash
uv sync --python 3.12 --extra dev --extra vector
```

然后在 `config.toml` 中启用 `[embeddings]`，执行：

```bash
steelhead --home ~/Steelhead index rebuild --vector
```

时间始终是线性主模型；向量只用于显式 `mode=semantic` 的内容相似度召回。

## Docker

需要 Docker Engine 与 Docker Compose v2：

```bash
cp .env.example .env
# 编辑 .env，替换三个随机 Token
docker compose build
docker compose up -d
docker compose ps
```

默认只监听 `127.0.0.1:8787`，数据保存在命名卷 `steelhead-data`。
如果 8787 已被占用，在 `.env` 中修改 `STEELHEAD_HOST_PORT`。
远程访问请通过 Tailscale Serve 暴露，不要把端口直接发布到公网。
完整说明见 `deploy/docker.md`。
