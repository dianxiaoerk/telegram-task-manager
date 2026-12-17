# Telegram Task Manager

新版正在 `codex/rebuild-v3` 从头实现。产品与架构见 [新版设计](docs/rebuild/design.md)，接口见 [API](docs/rebuild/api.md)，功能与验收边界见 [覆盖清单](docs/rebuild/acceptance.md)。旧生产基线留在根目录供参考，新版运行入口是 `task_manager/`，网页源码是 `web/`。

## 新版本地演示

要求 Python >=3.12、Node >=22.12。下面的演示只使用合成账号、虚拟 Telegram 客户端和独立数据库，不需要 Telegram 凭据。

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
npm --prefix web ci
npm --prefix web run build
.venv/bin/python -m task_manager --demo
```

打开 `http://127.0.0.1:20225`，选择演示登录。状态默认位于 `var/v3-demo/`，可以通过 `--data-dir` 改为其他独立目录。演示扫码是模拟配对，不提供真实 Telegram 授权二维码。源码变更后重跑前端 build；开发时另运行 `npm --prefix web run dev`，Vite 将 `/api` 转到本机 20225。

目前的闭环是任务创建/编辑/启停/删除、手动执行确认、消息匹配试算、模拟事件、账号管理和逐动作执行记录。正式 Telegram 适配器另行配置；真实账号与生产切换尚未验收。管理 Bot、AI 答题、复杂领取流程、参与中奖回填、通知和自动 R2 备份仍是后续工作，不能把此开发版当作完整替代版本。

## 新版验证

```bash
.venv/bin/python -B -m unittest discover -s tests_v3 -p 'test_*.py'
npm --prefix web test
npm --prefix web run build
```

浏览器验收需要先启动隔离演示服务，再运行桌面和移动端 Playwright 场景：

```bash
.venv/bin/python -m task_manager --demo --data-dir /tmp/tgm-e2e --port 20225
E2E_BASE_URL=http://127.0.0.1:20225 npm --prefix web run test:e2e
```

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

`upload` 仅在显式调用时上传通过校验的加密快照。密钥必须脱离 R2 单独保管。用返回的 `prefix` 和同一密钥执行 `download`，随后 `verify` 并恢复到新目录。长期备份目标按运行说明指向 Cloudflare R2，本仓库当前以假传输验证，尚未接入真实桶。

正式运行配置与恢复说明见 [运行说明](docs/rebuild/operations.md)。不读取旧 `.env`，也不自动导入旧账号、任务或会话。

## 旧生产基线

Telegram 多账号签到、红包及抽奖任务管理器，提供网页工作台和 Telegram 管理菜单。

本仓库于 2026-12-16 从凤凰城 ARM 当前运行版本 `2.18.1-beat.24cfd0e-security.15` 初始化，用于统一维护源码、测试和部署文档。初始导入的 29 个应用文件已与服务器进行 SHA-256 比较，全部一致。导入记录见 [源码基线](docs/BASELINE.md)。

## 功能

- Telegram QR 扫码登录、多账号及网页管理员权限。
- 定时签到、多步骤动作、可靠回执分类、执行历史和确认补签。
- 红包与抽奖消息匹配、领取流程、文字答题及可选 AI 配置。
- Telegram 逐任务管理、编辑确认和新建任务向导。
- 参与记录、开奖结果、动作去重及网页筛选。

## 开发环境

推荐 Python 3.12。Linux 使用与现有 Ubuntu 部署配套的依赖锁：

```bash
python3.12 -m venv .venv
.venv/bin/python -m pip install --require-hashes -r requirements-ubuntu.lock
```

`requirements.txt` 声明直接依赖；`requirements-ubuntu.lock` 固定 Python 3.12 的完整依赖及哈希，包含该版本所需的 `typing-extensions`。原 Python 3.13 锁文件 `requirements.lock` 保留用于对应环境。

首次本地运行时，将 `.env.example` 复制为 `.env`，在本机填写 Telegram API、通知机器人和初始网页管理员配置，然后从仓库根目录启动：

```bash
.venv/bin/python app.py
```

应用从当前工作目录读取 `.env`。默认后台地址为 `http://127.0.0.1:20224/`；真实 `.env`、账号会话及运行数据属于部署环境。详细操作见 [使用说明](使用说明.md)。

## 测试

```bash
.venv/bin/python -B -m unittest discover -s tests -p 'test_*.py'
.venv/bin/python -B tests/smoke_http.py
python3 scripts/check_repository.py
```

现有测试使用临时目录、虚拟 Telegram 客户端和本机 HTTP 服务，不需要真实 Telegram 凭据。GitHub Actions 使用 Python 3.12 运行相同检查。

## 目录

| 路径 | 内容 |
| --- | --- |
| `app.py` | 应用入口、鉴权、账号、签到执行和 HTTP API |
| `web_admin.html` | 网页任务工作台 |
| `bot_task_*.py` | Telegram 管理菜单及任务向导 |
| `sign_*.py` | 签到历史、回执和关联证据 |
| `grab_*.py` | 红包匹配、设置和领取流程 |
| `participation_history.py` | 持久参与及开奖结果记录 |
| `tests/` | 现有回归及 HTTP 联调测试 |
| `docs/` | 基线与部署维护说明 |
| `scripts/check_repository.py` | 检查 Git 索引中的敏感文件和常见密钥格式 |

## 维护与备份

后续开发从本仓库开始，按修改提交代码，运行测试后再发布指定提交。GitHub Actions 只执行检查；生产部署步骤见 [部署维护](docs/DEPLOYMENT.md)。

源码与配置模板存放于 GitHub 私有仓库。应用数据、SQLite、Telegram 会话及服务状态继续备份到 Cloudflare R2；密钥、必要接入配置和文档备份沿用 iCloud `服务器/`。`.gitignore` 和仓库检查脚本共同检查提交范围。

历史修复记录见 [SECURITY_FIXES.md](SECURITY_FIXES.md)。
