# Steelhead

一个只给自己用的、单实例的个人记忆内核。

- 设计文档：`docs/01-design.md`
- 技术文档：`docs/02-technical-implementation.md`
- 架构图：`docs/steelhead.md`
- Web 管理台设计稿 brief：`docs/04-web-ui-design.md`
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
- 可选向量检索（默认关闭）。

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
