# Steelhead

一个只给自己用的、单实例的个人记忆内核。

- 设计文档：`docs/01-design.md`
- 技术文档：`docs/02-technical-implementation.md`
- 架构图：`docs/steelhead.md`
- 协作约定：`AGENTS.md`
- 实施备忘：`TIP.md`

## 当前进度

Milestone 0 已开始：

- 项目骨架；
- SQLite schema v1 与版本化 migration；
- WAL、FTS5、完整性检查；
- `steelhead init` / `steelhead migrate` / `steelhead doctor`。

事件存储、物化视图、版本链和重建逻辑将在下一步实现。

## 开发

默认使用 Git Bash：

```bash
uv sync --python 3.12 --extra dev
uv run pytest
uv run steelhead --home /c/Users/Administrator/Steelhead init
uv run steelhead --home /c/Users/Administrator/Steelhead doctor
```

默认数据目录为 `~/Steelhead`，可用 `--home` 或 `STEELHEAD_HOME` 覆盖。
