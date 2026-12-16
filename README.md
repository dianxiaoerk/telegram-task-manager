# Telegram Task Manager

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
