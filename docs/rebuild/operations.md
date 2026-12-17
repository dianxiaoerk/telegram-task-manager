# 新版运行与恢复

当前为开发版本 3.0.0-dev.1。默认先使用演示环境验收；本文记录正式适配器的配置方式，不表示已获生产上线或真实 Telegram 动作授权。

## 运行

在仓库根目录安装 requirements.txt 和 web/package-lock.json 中的依赖，构建网页后运行：

```sh
.venv/bin/python -m task_manager --demo --host 127.0.0.1 --port 20225
```

默认数据目录 var/v3-demo/，包含 app.sqlite3、SQLite WAL/SHM、实例锁和演示客户端状态。演示数据可重建；不要将旧生产数据放入该目录。每个数据目录只允许一个进程；第二实例必须在恢复或连接账号前失败。

正式模式不加 --demo，必须由运行环境显式注入：

| 环境变量 | 说明 |
| --- | --- |
| TGM_ADMIN_USERNAME | 管理员名称，默认 admin |
| TGM_ADMIN_PASSWORD | 至少 20 字符；只用于管理员验证，不接受空密码 |
| TGM_API_ID / TGM_API_HASH | 自己的 Telegram 应用凭据 |
| TGM_DATA_DIR | 默认 var/v3-live/，与演示隔离 |
| TGM_HOST / TGM_PORT | 默认 127.0.0.1:20225 |
| TGM_COOKIE_SECURE | HTTPS 反代入口设置为 true |
| TGM_PUBLIC_ORIGIN | HTTPS 反代时显式设置浏览器来源，例如 https://tasks.example.com（无路径）；同时自动启用 Secure cookie |
| TGM_R2_ENDPOINT / TGM_R2_BUCKET | 显式备份命令使用的 R2 S3 endpoint 与 bucket |
| TGM_R2_ACCESS_KEY_ID / TGM_R2_SECRET_ACCESS_KEY | 仅供显式备份命令使用的 R2 访问凭据，不写入文件或日志 |
| TGM_R2_PREFIX | 可选的对象前缀，默认为空 |

不自动读取 .env，不复用旧环境变量、服务名或 session。真实凭据只放在受限运行配置中，不放入源码、命令示例或交接文档。HTTP 反代使用显式 TGM_PUBLIC_ORIGIN 校验浏览器来源，不盲目信任转发头；本轮尚未配置反向代理或 systemd 发布。

## 状态含义与限制

- submitted 是动作接口已返回，业务结果仍待核对，不代表签到成功、领取成功或中奖。
- unknown 是动作可能已经提交，不自动重发。操作者应先查看目标消息。
- 每日计划签到的手动与定时共用该时区日期的一次预留。即使失败/取消也不自动释放当天预留；专门的确认补签授权留待后续。仅手动签到可在新的明确确认后再次运行。
- 刚创建/改到当前分钟的计划从下一日开始，不补跑已过去的计划。
- monitor/reply 由新消息及编辑事件触发；同类任务针对同账号、固定目标、原消息只预留一次，重叠规则也不会产生第二次动作。
- 回复配额为保守预占：未知、取消或明确失败均不自动退回，以避免跨日期恢复时错误放大额度。撤回 0 秒表示立即撤回；仅删除客户端实际返回的本账号消息 ID。
- 复杂结果识别、确认补签、重试策略、展示归档与数据保留策略尚待后续实现，动作去重记录不自动过期或清空。

## 停止与恢复

用 Ctrl-C 或 SIGTERM 正常停止。程序停止调度与新动作，等待执行取消，关闭扫码与客户端，再关闭数据库并释放锁。启动将未完成的网络意图保留为 unknown，不能以重启代替重试确认。未发送的队列按当前任务版本、账号启用状态重新校验。

撤回义务独立于任务保存；删除任务不删除它。账号离线时暂停撤回，同一账号恢复后处理到期义务；撤回结果未知时不盲目重试。

## 长期备份与恢复要求

遵循用户跨项目规则：数据库、应用数据、账号 session 和服务状态备份保存到 Cloudflare R2，优先沿用该服务已有仓库与保留策略；密钥、必要接入配置和文档备份保存到 iCloud 服务器/。本轮只有可重建演示数据，未创建生产数据备份或接入 R2。

### 本地一致快照

新版提供 `scripts/backup_v3.py` 生成 R2 上传前的本地快照。执行前停止服务，确认没有其他写入实例，并为快照选择源目录之外的新路径：

```sh
.venv/bin/python scripts/backup_v3.py snapshot var/v3-live /private/tmp/tgm-snapshot
.venv/bin/python scripts/backup_v3.py verify /private/tmp/tgm-snapshot
.venv/bin/python scripts/backup_v3.py restore /private/tmp/tgm-snapshot /private/tmp/tgm-restore
```

快照包含 SQLite 一致副本、`sessions/` 普通文件和 `manifest.json`。清单记录格式版本、数据库 schema 版本、文件大小和 SHA-256。校验会拒绝符号链接、额外文件、篡改内容、损坏数据库和不完整清单。恢复目标必须不存在，已有目录不会被覆盖。快照与恢复子命令不保存凭据、不上传 R2，也不替代正式的加密、保留和恢复演练。

上传是独立的显式命令。它重新校验快照，再按 manifest 上传数据库、会话文件和清单，不运行应用调度。对象使用清单摘要命名空间，避免不同快照互相覆盖：

```sh
TGM_R2_ENDPOINT=... TGM_R2_ACCESS_KEY_ID=... TGM_R2_SECRET_ACCESS_KEY=... TGM_R2_BUCKET=... \
  .venv/bin/python scripts/backup_v3.py upload /private/tmp/tgm-snapshot
```

上传器使用 R2 的 S3 签名请求，错误信息不包含密钥。当前未配置真实 R2 凭据，测试使用假传输验证请求和对象清单。

正式发布前须补充并演练实际 R2 上传、加密、保留与恢复流程。快照必须在停止写入后复制完整数据库及 session 的 SQLite 配套文件，或使用 SQLite backup API；不能只拷贝一个仍在写入的主数据库。恢复到新独立目录，在隔离网关下核验 schema、账号/任务/历史数量、unknown 动作、配额和撤回义务，再申请真实连接验收。恢复旧备份后对可能已发出的动作保持 unknown，不静默清掉防重。
