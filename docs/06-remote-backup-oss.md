# Steelhead OSS 远程备份设计

- 状态：Draft v0.1
- 实现状态：备份上传、连通性检查和远程清理已实现；恢复不在本文范围
- 日期：2026-12-10
- 分支：`docs/oss-backup-design`
- 关联实现分支：`feat/oss-backup`（后续创建）
- 关联文档：`docs/01-design.md`、`docs/02-technical-implementation.md`、`docs/07-restore-on-restart.md`、`deploy/docker.md`

## 1. 背景

Steelhead 当前只生成本地加密备份：

```text
SQLite 在线快照
  → Fernet 加密
  → ~/Steelhead/backups/steelhead-YYYY-MM-DD-HHMMSS.sqlite.enc
```

本地备份解决了“数据库损坏”问题，但无法解决主机磁盘损坏、误删目录或整机丢失。目标是增加一个可选的阿里云 OSS 远程备份目标，把本地加密备份原样上传到：

```text
Bucket:   your-memory
Region:   cn-hangzhou
Endpoint: https://oss-cn-hangzhou.aliyuncs.com
Prefix:   bk/
```

### 1.1 连通性与读写实测

已完成只读连通性测试和临时对象读写测试：

- Bucket `your-memory` 存在且可访问；
- Region 为 `cn-hangzhou`；
- 存储类型为 `IA`（低频访问）；
- `bk/` 前缀可列出；
- 59 字节探针对象已完成 `put → head → get → list → delete`，全部成功；
- 1MB 随机文件完成上传、下载和 SHA-256 比对，内容一致；
- 测试对象已删除，`bk/` 下目前只剩零字节占位对象 `bk/`；
- 写权限验证通过，但真实备份上传仍需在实现阶段验收。

测试使用的 AccessKey 位于本机 `Downloads/AccessKey.csv`，不复制到仓库，不写入配置，不输出到日志。建议后续使用仅限 `your-memory/bk/*` 的 RAM 子账号，并在配置完成后轮换当前密钥。

## 2. 目标与非目标

### 2.1 目标

- 本地备份成功后，可选自动上传到 OSS；
- 上传的是现有 Fernet 加密文件，不改变本地加密格式；
- 上传后校验对象大小，避免“上传命令成功但内容不完整”；
- 支持按日期清理远程旧备份，默认保留 30 天；
- CLI 与 Web 管理台复用同一套备份流程；
- 远程失败时保留本地备份，并明确返回失败；
- 配置和凭据不进入 Git；
- Docker 部署可以直接使用该能力。

### 2.2 非目标

- 不上传 `backup.key`；
- 不在 OSS 侧做重新加密或二次打包；
- 不实现跨云、多目标同时上传；
- 不实现进程内定时器；自动备份继续由 systemd timer、Windows Task Scheduler 或外部 cron 触发；
- 不把 OSS 备份当作实时同步或主存储；
- 不暴露任何 OSS 工具给 MCP 模型；
- 不实现 OSS 对象版本管理、跨区域复制或生命周期规则管理。

## 3. 数据流

```text
steelhead backup
      │
      ├─ 1. 创建 SQLite 在线快照
      ├─ 2. 使用本地 backup.key 做 Fernet 加密
      ├─ 3. 写入本地备份目录
      ├─ 4. 按 retain 清理本地旧备份
      ├─ 5. [可选] 上传 bk/<filename> 到 OSS
      ├─ 6. [可选] head_object 校验 Content-Length
      └─ 7. [可选] 按 retain_days 清理远程旧对象
```

任何时刻本地备份都必须先成功。远程上传失败不能删除本地文件，也不能把本次命令报告为完全成功。

## 4. 配置设计

在 `config.toml` 增加：

```toml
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

字段说明：

| 字段 | 默认值 | 说明 |
|---|---|---|
| `enabled` | `false` | 是否在 `steelhead backup` 后自动上传 |
| `endpoint` | 空 | OSS Endpoint，必须是 HTTPS |
| `region` | `cn-hangzhou` | OSS Region，用于显示和校验 |
| `bucket` | 空 | Bucket 名称 |
| `prefix` | `bk/` | 对象键前缀，自动补尾部 `/` |
| `retain_days` | `30` | 远程备份保留天数；`0` 表示不自动清理 |
| `access_key_id_env` | `STEELHEAD_OSS_ACCESS_KEY_ID` | AccessKey ID 的环境变量名 |
| `access_key_secret_env` | `STEELHEAD_OSS_ACCESS_KEY_SECRET` | AccessKey Secret 的环境变量名 |

约束：

- `enabled=false` 时，普通 `backup` 不读取凭据、不发起网络请求；
- 显式 `backup --check-remote` 例外：即使 `enabled=false`，也允许做只读检查；
- `enabled=true` 但缺少 endpoint、bucket 或环境变量时，返回配置错误；
- TOML 只保存环境变量名，不保存 AK/SK；
- `prefix` 统一规范化为以 `/` 结尾；
- 不允许把 `backup.key` 放到 OSS 路径中。

## 5. 凭据与权限

### 5.1 环境变量

本地：

```bash
export STEELHEAD_OSS_ACCESS_KEY_ID="..."
export STEELHEAD_OSS_ACCESS_KEY_SECRET="..."
```

Docker：

```dotenv
STEELHEAD_OSS_ACCESS_KEY_ID=...
STEELHEAD_OSS_ACCESS_KEY_SECRET=...
```

Compose 通过 `env_file: .env` 注入容器；`.env` 已在 `.gitignore` 中忽略。

### 5.2 RAM 最小权限

建议为备份专用 RAM 用户授予：

- `oss:PutObject`
- `oss:GetObject`
- `oss:ListObjects`
- `oss:DeleteObject`
- 必要时 `oss:GetBucketInfo`

资源范围限制为：

```text
acs:oss:*:*:your-memory/bk/*
```

不要授予整桶管理、跨 Bucket 访问或账号级 OSS 管理权限。若现有 AccessKey 权限过大，配置完成后应轮换并替换为专用子账号。

### 5.3 密钥分离

`backup.key` 绝不上传 OSS：

- OSS 中只有密文；
- 本机或离线介质保存密钥；
- 没有密钥时，远程备份无法恢复；
- 文档和错误信息不得输出密钥内容。

## 6. CLI 设计

### 6.1 默认备份

```bash
steelhead --home ~/Steelhead backup
```

行为：

1. 本地备份和本地 `retain` 清理保持不变；
2. 如果 `[backup.remote].enabled=true`，自动上传；
3. 上传后校验对象大小；
4. 按 `retain_days` 清理远程旧备份；
5. 输出本地路径和远程对象信息。

### 6.2 只做本地备份

```bash
steelhead --home ~/Steelhead backup --no-upload
```

即使远程已启用，也不发起网络请求。

### 6.3 远程连通性检查

```bash
steelhead --home ~/Steelhead backup --check-remote
```

只读检查：

- 解析配置；
- 读取环境变量；
- `get_bucket_info()` 或等价只读接口；
- 列出 `bk/` 前缀；
- 返回 bucket、region、prefix、对象数量；
- 不创建本地备份，不写入、不删除任何对象。

JSON 输出示例：

```json
{
  "ok": true,
  "remote": {
    "bucket": "your-memory",
    "region": "cn-hangzhou",
    "prefix": "bk/",
    "objects": 1
  }
}
```

### 6.4 成功输出

```json
{
  "ok": true,
  "backup": "/data/backups/steelhead-2026-12-10-030000.sqlite.enc",
  "encrypted": true,
  "remote": {
    "bucket": "your-memory",
    "key": "bk/steelhead-2026-12-10-030000.sqlite.enc",
    "size": 123456,
    "etag": "...",
    "pruned": ["bk/steelhead-2026-10-01-030000.sqlite.enc"]
  }
}
```

`remote` 在未启用或 `--no-upload` 时为 `null` 或省略。

## 7. 对象命名与保留策略

### 7.1 对象键

```text
bk/<本地备份文件名>
bk/steelhead-YYYY-MM-DD-HHMMSS.sqlite.enc
```

本地文件名和远程对象名保持一致，便于下载后直接恢复。

### 7.2 清理规则

- 默认 `retain_days=30`；
- 只处理 `prefix` 下匹配 `steelhead-YYYY-MM-DD-HHMMSS.sqlite.enc` 的对象；
- 从文件名解析时间，按 `Asia/Shanghai` 计算日期；
- 跳过 `bk/` 零字节占位对象；
- 跳过无法解析的文件名和所有非匹配对象；
- `retain_days=0` 禁用远程清理；
- 删除失败只作为警告返回，不改变本次备份成功状态。

不使用 `bk/` 占位对象作为备份对象，也不在清理时删除它。

## 8. 失败语义

| 场景 | 行为 |
|---|---|
| 远程未启用 | 只做本地备份 |
| 配置缺失 | 返回 `REMOTE_BACKUP_CONFIG`，不创建远程对象 |
| AK/SK 缺失 | 返回 `REMOTE_BACKUP_CONFIG`，提示环境变量名 |
| OSS 网络/权限错误 | 返回 `REMOTE_BACKUP_FAILED`，携带 status/code/request_id |
| 上传成功但大小不符 | 返回 `REMOTE_BACKUP_FAILED`，保留本地文件 |
| 远程清理失败 | 本次备份成功，返回 `prune_errors` 警告 |
| `--no-upload` | 完全跳过远程逻辑 |

上传失败时：

- 本地备份文件必须保留；
- 命令退出码非 0；
- 错误信息包含本地备份路径，方便重试；
- 不自动重试（用户明确选择“失败即返回”）。

## 9. Web 管理台

`/admin/backups/create` 的“立即备份”使用与 CLI 相同的备份函数：

- 本地备份；
- 若远程启用则上传；
- 远程失败则返回错误 flash，但本地备份保留；
- 手动立即备份与外部定时备份相互独立。

备份页面增加只读展示：

- 远程备份是否启用；
- bucket；
- prefix；
- retain_days；
- 本次不持久化“最近一次远程上传结果”，页面只展示静态配置和最近本地备份。

不在 Web 页面展示 AK/SK，也不提供密钥下载。

## 10. Docker 部署

Docker 配置需要增加：

```toml
[backup.remote]
enabled = true
endpoint = "https://oss-cn-hangzhou.aliyuncs.com"
region = "cn-hangzhou"
bucket = "your-memory"
prefix = "bk/"
retain_days = 30
```

`.env` 增加：

```dotenv
STEELHEAD_OSS_ACCESS_KEY_ID=...
STEELHEAD_OSS_ACCESS_KEY_SECRET=...
```

容器内验证：

```bash
MSYS_NO_PATHCONV=1 docker compose exec steelhead \
  steelhead --home /data backup --check-remote
```

容器内实际备份：

```bash
MSYS_NO_PATHCONV=1 docker compose exec steelhead \
  steelhead --home /data backup
```

Docker 不增加内置定时器；每日执行仍由宿主机 cron、systemd timer 或 Windows Task Scheduler 负责。

## 11. 测试计划

### 11.1 单元测试

- 配置解析、默认值、prefix 规范化；
- `enabled=false` 不读取凭据、不发起请求；
- 缺少 endpoint/bucket/环境变量时返回配置错误；
- `--check-remote` 只读且不创建本地备份；
- `--no-upload` 跳过远程；
- 上传对象键为 `bk/<filename>`；
- 上传后校验 Content-Length；
- 非 `.sqlite.enc` 文件禁止上传；
- 上传失败返回非零，本地文件仍存在；
- 远程清理只删除匹配且过期的对象；
- `bk/` 占位对象永不删除；
- 管理台立即备份同样执行远程流程。

### 11.2 真实 OSS 验收

1. `backup --check-remote` 确认 bucket、region、prefix；
2. 写入临时探针对象并立即删除，确认 Put/Delete 权限；
3. 创建真实备份，确认对象存在且大小一致；
4. 下载对象，使用本地 `backup.key` 解密并恢复到临时数据库；
5. 验证清理规则不会删除 `bk/` 或未知对象；
6. Docker 容器内重复一次备份和恢复，测试完成后删除测试容器、卷和镜像。

### 11.3 回归测试

```bash
uv run pytest
```

## 12. 实施顺序

1. 从 `dev` 创建 `feat/oss-backup`；
2. 增加 `oss2` 依赖和 `[backup.remote]` 配置；
3. 实现远程检查、上传、校验、清理模块；
4. 接入 CLI 的 `--no-upload`、`--check-remote` 和 JSON 输出；
5. 接入管理台立即备份；
6. 更新 Docker 配置、`.env.example`、README 和部署文档；
7. 运行单元测试；
8. 用真实 OSS 做只读检查、临时写探针、真实备份、下载恢复；
9. 在 Docker 中重复验收；
10. 清理测试对象、容器、卷和镜像；
11. 提交实现分支，未明确要求不推送。

## 13. 明确假设

- Bucket、Endpoint、Region 不是秘密，可以写入本地配置或部署文档；
- AccessKey 只通过环境变量注入，不进入 Git；
- OSS 存储类型为 IA，备份文件很小，按天保留 30 天成本可接受；
- 远程只保存加密备份，密钥必须离线保存；
- 不实现进程内定时器；
- 附图中的地址拼接选项与本设计无关，不纳入范围。
