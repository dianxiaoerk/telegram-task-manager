# 新版运行与恢复

源码保留开发标识，发布版本和提交见 `/api/health`。正式接管、共享锁和回退见[发布手册](../RELEASE.md)。本文记录演示环境和正式适配器的配置方式。真实账号测试环境使用独立的 live 工作区。

## 运行

在仓库根目录安装 requirements.txt 和 web/package-lock.json 中的依赖，构建网页后运行：

```sh
.venv/bin/python -m task_manager --demo --host 127.0.0.1 --port 20225
```

默认数据目录 var/v3-demo/，包含 app.sqlite3、SQLite WAL/SHM、实例锁和演示客户端状态。演示数据可重建；不要将旧生产数据放入该目录。每个数据目录只允许一个进程；第二实例必须在恢复或连接账号前失败。

数据目录持久绑定 demo 或 live 模式，即使账号全部删除也保留模式。模式误用时，启动在演示填充、账号连接和恢复动作之前拒绝执行。

正式模式不加 --demo，必须由运行环境显式注入：

| 环境变量 | 说明 |
| --- | --- |
| TGM_ADMIN_USERNAME | 管理员名称，默认 admin |
| TGM_ADMIN_PASSWORD | 至少 20 字符；只用于管理员验证，不接受空密码 |
| TGM_API_ID / TGM_API_HASH | 自己的 Telegram 应用凭据 |
| TGM_AI_BASE / TGM_AI_MODEL / TGM_AI_KEY | 可选的 OpenAI 兼容 HTTPS 地址、模型与服务端密钥。管理员接口只展示域名、模型、超时和可用状态 |
| TGM_AI_TIMEOUT / TGM_AI_VISION | AI 请求超时秒数，默认 15。设置 true 可供任务选择图片能力，任务仍默认只用本地算术 |
| TGM_CONTROL_BOT_TOKEN / TGM_CONTROL_BOT_ADMIN_ID | 可选的管理 Bot 令牌和允许使用它的管理员 Telegram 数字 ID，需同时配置 |
| TGM_DATA_DIR | 默认 var/v3-live/，与演示隔离 |
| TGM_HOST / TGM_PORT | 默认 127.0.0.1:20225 |
| TGM_TIMEZONE | 工作区日界线，使用 IANA 时区名，默认 Asia/Shanghai；签到计划仍可各自指定时区 |
| TGM_COOKIE_SECURE | HTTPS 反代入口设置为 true |
| TGM_PUBLIC_ORIGIN | HTTPS 反代时显式设置浏览器来源，例如 https://tasks.example.com（无路径）；同时自动启用 Secure cookie |
| TGM_R2_ENDPOINT / TGM_R2_BUCKET | 显式备份命令使用的 R2 S3 endpoint 与 bucket |
| TGM_R2_ACCESS_KEY_ID / TGM_R2_SECRET_ACCESS_KEY | 仅供显式备份命令使用的 R2 访问凭据，不写入文件或日志 |
| TGM_R2_PREFIX | 可选的对象前缀，默认为空 |

应用从运行环境读取 TGM 变量，独立保存登录会话。正式测试实例的 systemd 配置在 `deploy/systemd/tgm-v3-live.service`。通过 SSH 本地转发访问时，TGM_PUBLIC_ORIGIN 与浏览器实际使用的来源一致。真实凭据只放在受限运行配置中。

### 本机只读桥接

在服务环境中设置与 NotifyHub 一致的 `TGM_BRIDGE_TOKEN`，留空时关闭。仅允许从 127.0.0.1 或 ::1 直连并发送 `X-Bridge-Token`，反向代理应拦截 `/api/bridge/`。共享 Bot 由 NotifyHub 独占时，设置 `TGM_CONTROL_BOT_ENABLED=false` 或清空 `TGM_CONTROL_BOT_TOKEN`，重启服务即可。新增和编辑任务统一在网页控制台完成。

### Telegram 管理 Bot

在正式环境为该服务加载 `deploy/systemd/tgm-v3-live.service.d/bot.conf`，将 Bot 令牌和管理员 ID 放在仅 root 可读的 `/etc/tgm-v3-live/bot.env`。Bot 使用 V3 独立会话，用同一账号的旧服务须先退出。应用启动时核对 Bot 身份，连接状态在工作空间设置中显示。管理员从私聊发送「设置」或 `/start` 打开菜单，任务启停和手动签到均在单独确认后通过 V3 执行。新的 Bot 会话可用令牌重新建立，恢复时按密钥备份规则管理令牌。

管理员可向管理 Bot 私聊发送群消息的 t.me 链接，或转发附带原群和原消息编号的消息。V3 用已启用的匹配任务账号回读原消息，按任务用途显示一次性的「领取红包」或「参与抽奖」按钮。发送消息只预览，按钮确认后使用同一个监听执行器和原消息防重键。已存在执行记录时可以直接查看进度。小程序仍在工作台确认打开。

## 状态含义与限制

- 使用「工作空间设置 → AI 答题」验证文字和图片。仅合成题测试会触发该诊断调用。单项任务按配置决定是否将合格的普通题交给 AI。模型输出必须与一个完整按钮匹配。提交前再次核对原群消息、机器人消息及选项。
- 小程序入口由管理员在执行详情里确认，超时、活动失效或更换账号后需回到原消息核对。Telegram 链接通过本机客户端打开，WebView 型入口向 Telegram 申请应用页面，实际抽奖依赖活动方。

- submitted 是动作接口已返回，业务结果仍待核对，不代表签到成功、领取成功或中奖。
- unknown 是动作可能已经提交，不自动重发。操作者应先查看目标消息。
- 每日计划签到的手动与定时共用该时区日期的一次预留。即使失败/取消也不自动释放当天预留；专门的确认补签授权留待后续。仅手动签到可在新的明确确认后再次运行。
- 刚创建/改到当前分钟的计划从下一日开始，不补跑已过去的计划。
- 下次计划时间使用实际日期预留，已消耗当天预留时显示下一日期。夏令时不存在的当地时间跳过，重复小时仍共用当天预留。
- monitor/reply 由新消息及编辑事件触发；同类任务针对同账号、固定目标、原消息只预留一次，重叠规则也不会产生第二次动作。
- 回复配额为保守预占：未知、取消或明确失败均不自动退回，以避免跨日期恢复时错误放大额度。撤回 0 秒表示立即撤回；仅删除客户端实际返回的本账号消息 ID。
- 回复每日额度按工作区时区切日，默认 Asia/Shanghai；计划签到仍独立使用任务 schedule 中的 IANA 时区。
- 复杂结果识别、确认补签、重试策略、展示归档与数据保留策略尚待后续实现，动作去重记录不自动过期或清空。
- 正常接收上限为 256 项未结束执行，共享 4 个网络提交名额。同账号同目标顺序执行，等待步骤让出网络名额。超限手动请求返回可重试错误，超限消息事件保存取消原因并保持去重。

## 停止与恢复

用 Ctrl-C 或 SIGTERM 正常停止。程序停止调度与新动作，等待执行取消，关闭扫码与客户端，再关闭数据库并释放锁。启动将未完成的网络意图保留为 unknown，不能以重启代替重试确认。未发送的队列按当前任务版本、账号启用状态重新校验。

撤回义务独立于任务保存；删除任务不删除它。账号离线时暂停撤回，同一账号恢复后处理到期义务；撤回结果未知时不盲目重试。

当前使用 schema v2。合法的 V3 v1 数据在打开时以单事务升级，保留任务、执行、防重、额度和撤回记录，并增加工作区模式、账号版本、任务创建操作与演示消息计数。版本不符、必要表缺失或结构异常会阻止启动，已有空数据库文件也会报错。应使用完整快照恢复这些故障。

恢复后的账号只读取恢复目录中的会话。V3 初版记录的绝对扫码路径仅用于识别相对文件名，不会连接原目录。正式连接重新核对授权用户与 tg_ID，一旦会话缺失或身份不符，该账号会显示连接异常。

任务创建请求通过幂等标识支持断线重试。编辑版本冲突会合并未触碰字段并要求重新预览。删除弹窗发现任务或账号更新后失效，需要核对当前内容再确认。账号重新扫码登录会获得更高版本，旧页面请求无法修改新绑定。运行详情单独展示撤回的消息编号、状态、时间与原因。

## 长期备份与恢复要求

数据库、应用数据、账号 session 和服务状态备份保存到 Cloudflare R2，密钥、接入配置和文档备份保存到 iCloud 服务器/。受管实例通过 `tgm-v3-live-backup.timer` 持共享锁调用独立安装的快照单元，使用独立的 `tgm-v3-live` 标签。Restic 恢复出的快照支持下方的 verify 和 restore 操作。

### 本地一致快照

新版提供 `scripts/backup_v3.py` 生成 R2 上传前的本地快照。执行前停止服务，确认没有其他写入实例，并为快照选择源目录之外的新路径：

```sh
.venv/bin/python scripts/backup_v3.py snapshot var/v3-live /private/tmp/tgm-snapshot
.venv/bin/python scripts/backup_v3.py verify /private/tmp/tgm-snapshot
.venv/bin/python scripts/backup_v3.py restore /private/tmp/tgm-snapshot /private/tmp/tgm-restore
```

本地快照目录包含 SQLite 数据库、`sessions/` 文件和明文 `manifest.json`，按含有登录凭据的数据保护。清单记录格式版本、数据库 schema 版本、文件大小和 SHA-256。校验会拒绝符号链接、额外文件、篡改内容、损坏数据库和不完整清单。恢复目标必须不存在，已有目录不会被覆盖。R2 的 `upload` 会在传输前加密每个文件和 manifest，本地快照不会被改写或加密。

上传是独立的显式命令。它重新校验本地快照，再将数据库、会话文件和清单分别用 AES-256-GCM 客户端加密后上传，不运行应用调度。R2 对象名不包含原始文件路径，manifest 也加密；对象认证数据绑定备份 ID 和对象编号。R2 仍可观察对象数量、密文大小与传输时间，无法从加密 manifest 直接读取路径和校验清单。

密钥是 32 字节高熵值，以 64 位十六进制环境变量 `TGM_BACKUP_ENCRYPTION_KEY` 提供。可用 `.venv/bin/python -c 'import secrets; print(secrets.token_hex(32))'` 生成。它与 R2 API 密钥分开保管，按项目约定将密钥和恢复说明保存至 iCloud `服务器/`。丢失密钥后不能解密远端快照。不要把该值提交到仓库或保存到 R2。

上传只传递已验证快照。真实环境从受限配置提供 R2 凭据和备份密钥：

```sh
TGM_R2_ENDPOINT=... TGM_R2_ACCESS_KEY_ID=... TGM_R2_SECRET_ACCESS_KEY=... TGM_R2_BUCKET=... TGM_R2_PREFIX=tgm \
TGM_BACKUP_ENCRYPTION_KEY=... \
  .venv/bin/python scripts/backup_v3.py upload /private/tmp/tgm-snapshot
```

此命令行上传器使用 R2 的 S3 签名请求，错误信息不包含密钥。测试使用假传输验证上传和恢复。上传输出的 `prefix` 是下载定位符。

快照工具持有与 Runtime 相同的独占锁，服务仍在运行时无法复制会话。清单校验包含数据库版本、必要结构、外键和正式账号会话，目录无法读取时整次失败。快照格式仍为 v1，可原样保存并验证 schema v1 或 v2。恢复目标必须位于源快照目录之外，发布时再次保证目标不存在。

每个加密对象逐块校验本地快照内容，manifest 最后上传作为完整标记。每个对象带条件写入，避免覆盖已有对象。相同快照和密钥映射到相同备份前缀。若上传响应丢失或对象已存在，客户端会读取远端对象，验证认证标签、明文大小及 SHA-256；manifest 还会与本地加密清单逐字节比较。只有通过验证的对象才会跳过。重试时缺少的对象会新传；若一次 PUT 未确认且随后无法读取、核验该对象，当前命令会停止并输出备份前缀，之后重新运行 `upload` 再试。内容不匹配时保留远端对象并停止。成功结果中的 `uploaded_bytes` 表示本轮通过成功响应确认的上传字节数，`verified_existing_objects` 表示核验后复用的对象数。

将上传结果中的前缀传给 `download`。下载先认证加密清单，再按其对象编号取回数据，验证认证标签、明文大小、manifest、数据库结构和会话路径，全部通过后才发布到新的本地快照目录：

```sh
TGM_R2_ENDPOINT=... TGM_R2_ACCESS_KEY_ID=... TGM_R2_SECRET_ACCESS_KEY=... TGM_R2_BUCKET=... TGM_R2_PREFIX=tgm \
TGM_BACKUP_ENCRYPTION_KEY=... \
  .venv/bin/python scripts/backup_v3.py download '<复制 upload 输出的 prefix>' /private/tmp/tgm-downloaded
.venv/bin/python scripts/backup_v3.py verify /private/tmp/tgm-downloaded
.venv/bin/python scripts/backup_v3.py restore /private/tmp/tgm-downloaded /private/tmp/tgm-restored
```

当前客户端只需要 `PutObject` 与 `GetObject` 权限，不列举或删除对象。R2 桶级保留策略与恢复演练仍需按选定的保留要求配置和验收。

正式发布前须演练真实 R2 上传、下载和恢复流程。快照必须在停止写入后复制完整数据库及 session 的 SQLite 配套文件，或使用 SQLite backup API；不能只拷贝一个仍在写入的主数据库。恢复到新独立目录，在隔离网关下核验 schema、账号／任务／历史数量、unknown 动作、配额和撤回义务，再申请真实连接验收。恢复旧备份后对可能已发出的动作保持 unknown，不静默清掉防重。
