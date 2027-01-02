# Telegram Task Manager

本仓库维护 V3。产品与架构见 [新版设计](docs/rebuild/design.md)，接口见 [API](docs/rebuild/api.md)，功能与验收边界见 [覆盖清单](docs/rebuild/acceptance.md)。运行入口是 `python -m task_manager`，网页源码是 `web/`。

正式版本从 3.0.0 起，主线检查通过后由 GitHub Actions 发布。安装、模拟拉取、备份、手动回退和验收见 [V3 发布手册](docs/RELEASE.md)。

## 新版本地演示

要求 Python 3.12、Node >=22.12。下面的演示只使用合成账号、虚拟 Telegram 客户端和独立数据库，不需要 Telegram 凭据。

```bash
python3.12 -m venv .venv
.venv/bin/python -m pip install --require-hashes -r requirements-ubuntu.lock
npm --prefix web ci
npm --prefix web run build
.venv/bin/python -m task_manager --demo
```

打开 `http://127.0.0.1:20225`，选择演示登录。状态默认位于 `var/v3-demo/`，可以通过 `--data-dir` 改为其他独立目录。演示扫码是模拟配对，不提供真实 Telegram 授权二维码。源码变更后重跑前端 build；开发时另运行 `npm --prefix web run dev`，Vite 将 `/api` 转到本机 20225。

## 创建第一个任务

在「账号管理」连接账号后，进入「任务中心」选择预设。选中账号后，可搜索最近对话中的群、频道或机器人，或手动输入公开群主页、@用户名、数字 ID。预设默认保存为停用，勾选「保存后启用」可立即启用。

- **群组签到**　按群公告填写「签到」或 `/checkin` 等指令。点「添加消息」逐条设置，或用「按行导入」一次加入多条。一个输入框内的换行保留在同一条消息。新增间隔默认 5 秒，填 0 可连续发送。可选首条延迟、独立间隔或批量设置，填写随机上限后按区间抽取等待时长。消息与等待合计最多 20 步，每步等待最多 3600 秒，按上限累计最多 7200 秒。手动与定时签到共用计划当天的一次机会。
- **群组抢红包**　按实际消息填写正文关键词和群里的完整按钮文字。直接领取只点原消息里唯一匹配的回调按钮。机器人答题、小程序抽奖和自动识别需要绑定领取机器人。匹配的 Telegram 启动链接会向指定机器人发送带活动参数的 /start 指令。小程序需在执行详情中确认打开，参与情况以活动方结果为准。
- **关键词回复**　填写触发词、回复内容和每日上限，可选自动撤回。自定义任务支持组合发送、等待和点击等步骤。

普通算术选择题默认在本地计算。每次最多处理 1–3 道题，按配置等待 5–300 秒。可在「工作空间设置 → AI 答题」用合成题测试服务，测试消耗服务额度。在每项任务的「机器人答题」或「自动识别」里选择 AI 后，才会把符合条件的普通选择题题干、按钮选项和获选模式允许的题图发送给已配置的服务。图片模式仅处理带可识别活动说明的普通照片。登录、验证码、人机验证、题意不明或答案不唯一时请到 Telegram 手动处理。

预览中的「用群消息试算」与「试算机器人题目」均为本地检查。运行记录里的「已提交」表示客户端已响应，签到和领取结果以目标对话中的回执为准。

## 从 NotifyHub 打开工作台

免密入口默认关闭。仅单进程 live 实例在 `TGM_SSO_ENABLED=true`、已配置专用 `TGM_BRIDGE_TOKEN`、`TGM_PUBLIC_ORIGIN=https://tg.zhangzk.cn` 且 Secure Cookie 生效时支持。HTTPS 来源会自动启用 Secure。**开启后，持有桥凭据的本机程序可换取管理员会话**。先按[发布手册](docs/RELEASE.md)确认凭据仅供可信 NotifyHub 直连使用。

NotifyHub 在主人点击时向 `http://127.0.0.1:20228/api/bridge/sso/ticket` 发送带唯一 `X-Bridge-Token` 的 POST，JSON 为 `{}`。返回的票据只放在 `/sso` 的 URL 片段中，有效期 30 秒。工作台仅在顶层页面可见、已激活且清除片段后同源 POST 兑换。GET 和 HEAD 不消费。最多保留 8 张有效票，过期或用过的票须重新申请。能读取完整链接并执行前台脚本或主动兑换的预览器也能抢兑。不要转发链接、截图或记录请求正文。

新会话只在实际打开的浏览器内有效，最长 12 小时，Cookie 为 HttpOnly、Secure、SameSite=Lax。已有有效会话不续期、不改写，密码登录保持 Strict。兑换失败、浏览器限制脚本或 Cookie、换浏览器时可重新打开控制台或从干净的根地址使用密码登录。服务重启会清空全部会话和票据。

## 新版验证

```bash
.venv/bin/python -B -m unittest discover -s tests_v3 -p 'test_*.py'
npm --prefix web test
npm --prefix web run build
.venv/bin/python -B -m scripts.smoke_http
.venv/bin/python scripts/check_repository.py
```

浏览器验收需要先启动隔离演示服务，再运行桌面和移动端 Playwright 场景：

```bash
.venv/bin/python -m task_manager --demo --data-dir /tmp/tgm-e2e --port 20225
PATH="$PWD/.venv/bin:$PATH" E2E_BASE_URL=http://127.0.0.1:20225 npm --prefix web run test:e2e
```

其中免密用例需要本机 Chrome 和 OpenSSL，会自行启动隔离 HTTPS 服务，单独运行见[发布手册](docs/RELEASE.md)。

合成性能检查使用 `.venv/bin/python scripts/benchmark_v3.py`，只操作临时 SQLite 数据，不读取运行目录。

新版提供本地快照工具作为 R2 上传前的准备步骤。执行前先停止服务，并确认目标目录不含真实生产数据：

```bash
.venv/bin/python scripts/backup_v3.py snapshot var/v3-live /private/tmp/tgm-snapshot
.venv/bin/python scripts/backup_v3.py verify /private/tmp/tgm-snapshot
.venv/bin/python scripts/backup_v3.py restore /private/tmp/tgm-snapshot /private/tmp/tgm-restore
# 显式上传前由受限运行环境提供 R2 凭据和独立的 64 位十六进制备份密钥
TGM_R2_ENDPOINT=... TGM_R2_ACCESS_KEY_ID=... TGM_R2_SECRET_ACCESS_KEY=... TGM_R2_BUCKET=... \
TGM_BACKUP_ENCRYPTION_KEY=... \
  .venv/bin/python scripts/backup_v3.py upload /private/tmp/tgm-snapshot
```

`upload` 仅在显式调用时上传通过校验的加密快照。密钥必须脱离 R2 单独保管。用返回的 `prefix` 和同一密钥执行 `download`，随后 `verify` 并恢复到新目录。已部署的 V3 测试服务使用独立的 Restic 定时备份，具体见运行说明。

正式运行配置与恢复说明见 [运行说明](docs/rebuild/operations.md)。不读取旧 `.env`，也不自动导入旧账号、任务或会话。
