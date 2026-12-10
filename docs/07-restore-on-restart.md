# Steelhead Web 触发重启恢复设计

- 状态：Draft v0.1
- 实现状态：未实现，仅设计
- 日期：2026-12-10
- 分支：`docs/oss-backup-design`
- 关联文档：`docs/06-remote-backup-oss.md`、`deploy/docker.md`
- 结论：保留“重启恢复”，自动化 Web 点击、远程拉取、容器重启和启动前恢复

## 1. 背景

当前恢复方式是：

```text
停止 steelhead-mcp
  → 下载或准备备份文件
  → steelhead backup-restore <file> --yes
  → 重新启动 steelhead-mcp
```

这已经足够安全，但需要人工执行多个步骤。目标是增加一个 Web 管理台入口：

```text
管理员在 Web 选择远程备份
  → 点击恢复
  → 服务自动请求容器重启
  → 容器启动前从 OSS 拉取备份并恢复
  → 恢复成功后启动 MCP
```

仍然使用“重启恢复”，不实现在线恢复，也不在运行中的 SQLite 上替换数据库文件。

## 2. 目标与非目标

### 2.1 目标

- Web 管理台可以列出 `bk/` 下的远程加密备份；
- 管理员点击恢复后，不需要手工下载、解密、停服和启动；
- 恢复过程中不需要给容器挂载 Docker Socket；
- 恢复失败时保留原数据库或可回滚；
- 恢复成功后 MCP 自动恢复服务；
- 操作有明确的二次确认和审计结果；
- 继续遵守现有安全边界：模型不能触发恢复，备份密钥不上传 OSS。

### 2.2 非目标

- 不实现在线恢复或零停机恢复；
- 不在 MCP 工具列表中增加恢复能力；
- 不允许模型选择任意 OSS Key；
- 不实现多容器、多副本或滚动恢复；
- 不实现自动拉取 `backup.key`；
- 不实现远程对象版本管理或跨区域复制。

## 3. 总体流程

```text
浏览器 /admin/backups
        │
        │ 选择 bk/steelhead-*.sqlite.enc
        │ 输入确认文本
        ▼
POST /admin/restore
        │
        ├─ 校验 Admin Token / 会话 / CSRF
        ├─ 校验对象键白名单
        ├─ 原子写入 /data/.restore-request.json
        └─ 返回 202 或跳转到恢复状态页
                    │
                    ▼
        steelhead-mcp 进程退出
                    │
                    ▼
        Docker restart: unless-stopped
                    │
                    ▼
        容器 entrypoint 启动
                    │
                    ├─ 检测 .restore-request.json
                    ├─ 从 OSS 下载对象
                    ├─ 校验大小 / SHA-256
                    ├─ 创建 pre-restore 安全备份
                    ├─ 使用 backup.key 解密
                    ├─ steelhead backup-restore --yes
                    ├─ doctor 校验
                    ├─ 失败则回滚
                    └─ 启动 steelhead-mcp
```

恢复期间浏览器会失去与当前容器的连接；页面可以显示“容器正在重启，请稍后刷新”。

## 4. 组件设计

### 4.1 Web 管理台

新增页面/操作：

```text
GET  /admin/backups                 查看本地和远程备份
GET  /admin/restore                 选择远程备份并确认
POST /admin/restore                 创建恢复请求
GET  /admin/restore/status          查看最近一次恢复结果
```

要求：

- 只允许已登录 Admin 用户；
- 必须是 `POST` + CSRF；
- 必须输入确认文本，例如 `RESTORE`；
- 只能从管理台列出的 `bk/steelhead-*.sqlite.enc` 中选择；
- 不允许提交任意 URL、任意路径或桶外对象；
- 不通过 MCP 暴露恢复工具。

远程列表由 OSS 只读接口生成：

```text
bucket: your-memory
prefix: bk/
filter: steelhead-*.sqlite.enc
```

列表显示：

- 文件名；
- 大小；
- 上传时间；
- 是否加密（按 `.enc` 后缀）；
- 可选 SHA-256（来自备份上传时写入的对象元数据）。

### 4.2 恢复请求文件

Web 进程不直接操作 Docker，只写一个请求文件：

```json
{
  "request_id": "uuid",
  "object_key": "bk/steelhead-2026-12-10-030000.sqlite.enc",
  "expected_size": 234936,
  "expected_sha256": "可选，存在时校验",
  "requested_at": "2026-12-10T12:00:00+08:00",
  "requested_by": "admin"
}
```

文件路径：

```text
/data/.restore-request.json
```

写入要求：

- 先写 `.restore-request.json.tmp`；
- `os.replace()` 原子替换；
- 文件权限 `0600`；
- 不接受空对象键、路径穿越、`..`、绝对路径或非 `bk/` 前缀。

### 4.3 进程退出

Web 请求成功写入请求文件后：

1. 返回 `202 Accepted`，或跳转到恢复状态页；
2. 延迟约 1 秒，确保 HTTP 响应已经发出；
3. 主进程以专用退出码退出，例如 `75`；
4. Docker 的 `restart: unless-stopped` 自动重启容器。

如果容器没有配置 restart policy，则不会自动重启；Docker 部署必须使用 Compose 或等效配置。

不使用 `docker.sock`，也不从 Web 容器内部调用 `docker restart`。

### 4.4 Entrypoint

Dockerfile 从直接启动 MCP：

```dockerfile
ENTRYPOINT ["steelhead-mcp"]
```

改为启动脚本：

```dockerfile
ENTRYPOINT ["/usr/local/bin/steelhead-entrypoint"]
CMD ["--home", "/data", "--transport", "http", "--host", "0.0.0.0", "--port", "8787"]
```

`steelhead-entrypoint` 逻辑：

```text
if /data/.restore-request.json exists:
    mv request -> request.processing
    run steelhead restore-remote --request request.processing --yes
    if success:
        remove request.processing
        write /data/.restore-result.json success
    else:
        write /data/.restore-result.json failed
        mv request.processing -> request.failed
        start original steelhead-mcp
else:
    exec steelhead-mcp "$@"
```

启动脚本仍然以镜像内的 `steelhead` 非 root 用户运行，不改变现有权限模型。

### 4.5 远程恢复命令

新增仅供本地/entrypoint 使用的一次性命令：

```bash
steelhead --home /data restore-remote \
  --request /data/.restore-request.processing \
  --yes
```

它不是 MCP 工具，语义是：

1. 读取请求 JSON；
2. 校验对象键白名单；
3. 使用 `STEELHEAD_OSS_*` 环境变量连接 OSS；
4. 下载到 `/data/backups/.restore-<request_id>.sqlite.enc`；
5. 校验 Content-Length 和可选 SHA-256；
6. 创建 pre-restore 安全备份；
7. 调用现有 `restore_backup(..., yes=True)`；
8. 运行 `doctor`；
9. 成功返回 0，失败返回非 0。

该命令要求 MCP 服务未运行；entrypoint 在启动 MCP 之前调用它。

## 5. Docker 配置

Compose 必须保留：

```yaml
restart: unless-stopped
```

管理台和 OSS 配置：

```toml
[admin]
enabled = true
base_path = "/admin"
token_env = "STEELHEAD_ADMIN_TOKEN"

[backup.remote]
enabled = true
endpoint = "https://oss-cn-hangzhou.aliyuncs.com"
region = "cn-hangzhou"
bucket = "your-memory"
prefix = "bk/"
retain_days = 30
access_key_id_env = "STEELHEAD_OSS_ACCESS_KEY_ID"
access_key_secret_env = "STEELHEAD_OSS_ACCESS_KEY_SECRET"
```

`.env` 中必须有：

```dotenv
STEELHEAD_ADMIN_TOKEN=...
STEELHEAD_OSS_ACCESS_KEY_ID=...
STEELHEAD_OSS_ACCESS_KEY_SECRET=...
```

`/data` 必须持久化，并且包含：

```text
/data/data/steelhead.sqlite
/data/backup.key
/data/backups/
```

`backup.key` 不进入 OSS，不进入 Git，不通过管理台下载。

## 6. 恢复与回滚细节

### 6.1 pre-restore 安全备份

在替换当前数据库前执行：

```text
steelhead --home /data backup --no-upload
```

生成例如：

```text
/data/backups/pre-restore-2026-12-10-120500.sqlite.enc
```

如果创建安全备份失败，则中止恢复，不修改当前数据库。

### 6.2 恢复顺序

```text
1. 校验请求文件
2. 下载远程对象
3. 校验大小/SHA-256
4. 创建 pre-restore 备份
5. 解密到临时数据库
6. 在临时数据库上运行 doctor
7. 原子替换当前数据库
8. 重新运行 doctor
9. 成功：写 result=success，启动 MCP
10. 失败：用 pre-restore 备份回滚，写 result=failed，启动原服务
```

第 5、6 步必须在替换前完成，避免无效备份覆盖当前数据库。

### 6.3 恢复状态文件

建议写入：

```json
{
  "request_id": "uuid",
  "status": "success",
  "object_key": "bk/steelhead-2026-12-10-030000.sqlite.enc",
  "restored_at": "2026-12-10T12:05:00+08:00",
  "message": "restore completed"
}
```

路径：

```text
/data/.restore-result.json
```

管理台只读展示最近一次结果，不把结果写入 MCP 记忆。

### 6.4 中断处理

- `.restore-request.json` 存在：正常处理；
- `.restore-request.processing` 存在：说明上次恢复中断，移动到 `.failed`，启动原服务并记录错误；
- `.restore-request.failed` 存在：不自动重试，等待管理员处理；
- 数据库替换使用临时文件 + `os.replace()`，避免半替换文件。

## 7. 失败语义

| 场景 | 结果 |
|---|---|
| 未登录或 CSRF 失败 | 401/403，不创建请求 |
| 对象键不在 `bk/steelhead-*.sqlite.enc` | 400，拒绝 |
| 请求文件写入失败 | 500，不退出进程 |
| 容器没有 restart policy | 不重启，页面提示配置错误 |
| OSS 下载失败 | 不替换数据库，启动原服务，result=failed |
| 解密失败 | 不替换数据库，启动原服务，result=failed |
| 临时库 doctor 失败 | 不替换数据库，启动原服务，result=failed |
| 替换后 doctor 失败 | 回滚 pre-restore，启动原服务，result=failed |
| 恢复成功 | 删除请求，启动 MCP，result=success |

## 8. 安全边界

- 不挂载 Docker Socket；
- 不允许 MCP 模型调用恢复接口；
- 恢复接口只接受 Admin Token 会话；
- 使用 CSRF、二次确认和对象键白名单；
- 只接受 `your-memory/bk/` 下的预定义文件名；
- 限制下载大小，例如最大 512MB；
- 校验大小和可选 SHA-256；
- 不上传、下载或显示 `backup.key`；
- 管理台只在 loopback 或 Tailscale 后使用，不暴露公网；
- 恢复失败不循环重启，避免容器进入 restart loop。

## 9. 测试计划

### 9.1 单元测试

- 恢复请求文件原子写入和 JSON 校验；
- 路径穿越、绝对路径、桶外 Key 被拒绝；
- 非 `.enc` 文件被拒绝；
- Admin 登录、CSRF、确认文本校验；
- entrypoint 状态机：
  - 无请求时正常启动；
  - success 分支；
  - download/decrypt/doctor 失败分支；
  - `.processing` 中断分支；
  - failed 请求不会无限重启；
- 远程列表只返回 `bk/steelhead-*.sqlite.enc`；
- result 文件不包含密钥或敏感内容。

### 9.2 Docker 集成测试

1. 构建带 entrypoint 的镜像；
2. 创建测试数据卷和测试数据库；
3. 上传一个测试备份到 `bk/`；
4. 通过管理台或直接写入请求文件触发恢复；
5. 确认容器自动重启；
6. 确认恢复后数据与备份一致；
7. 用坏 Key、错误大小、恶意对象键分别测试失败路径；
8. 确认失败后原数据库仍可启动；
9. 测试完成后删除测试容器、卷、临时对象和镜像。

### 9.3 回归测试

```bash
uv run pytest
```

并保留现有：

```bash
steelhead --home /data backup-restore <file> --yes
```

作为没有 Docker 或管理台时的人工兜底。

## 10. 实施顺序

1. 基于 `dev` 创建 `feat/restore-on-restart`；
2. 先完成 OSS 远程备份上传和 `bk/` 列表（依赖 `docs/06-remote-backup-oss.md`）；
3. 增加恢复请求/结果文件格式和校验；
4. 增加 `restore-remote` 一次性命令；
5. 增加 Docker entrypoint 和 `restart: unless-stopped` 验证；
6. 增加管理台远程备份列表与 `POST /admin/restore`；
7. 完成单元测试和 Docker 集成测试；
8. 更新 `deploy/docker.md` 和运维说明；
9. 真实 OSS + 测试容器验收；
10. 清理测试对象、容器、卷和镜像。

## 11. 明确假设

- 恢复仍然需要重启 MCP 进程，接受数秒到数十秒不可用；
- 容器使用 Docker Compose 的 `restart: unless-stopped`；
- OSS 中只有加密备份，`backup.key` 保留在 `/data` 或离线介质；
- 管理台默认关闭，需要显式启用并只在本机或 Tailscale 后访问；
- 不实现 Docker Socket 控制，也不实现真正零停机恢复。
