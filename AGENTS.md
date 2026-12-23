# 项目维护约定

- 本仓库是 Telegram Task Manager 的正式源码维护入口。V3 入口为 `python -m task_manager`。
- 保持现有业务模块和数据格式；每次修改围绕用户当前任务，避免无关格式化或批量改名。原环境变量和 systemd 服务名属于已有部署接口。
- 配置、数据和会话目录在运行时生成。提交代码前检查 Git 索引，不提交真实 `.env`、密钥、Telegram 会话、数据库或运行日志。模板使用占位值。
- 常规回归：`python -B -m unittest discover -s tests_v3 -p 'test_*.py'`。HTTP 联调：`npm --prefix web run build && python -B -m scripts.smoke_http`。仓库检查：`python scripts/check_repository.py`。
- 测试使用临时数据和虚拟 Telegram 客户端。涉及真实消息、领取、账号清理或生产部署时，按用户当前任务授权执行。
- GitHub 工作流执行代码检查和测试；生产发布采用明确的提交或标签。功能开发分支使用 `codex/` 前缀，默认新建 PR 为草稿。
- 应用数据、数据库、会话及服务状态备份使用 Cloudflare R2；密钥、必要接入配置和文档备份使用 iCloud `服务器/`。沿用已有仓库与保留策略。
