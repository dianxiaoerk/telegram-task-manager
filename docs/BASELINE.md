# 初始源码基线

- 仓库名称：`telegram-task-manager`。
- 初始化日期：2026-12-16。
- 初始版本：`2.18.1-beat.24cfd0e-security.15`。
- 来源：凤凰城 ARM 正在运行的程序及对应本地维护副本。
- 线上目录：`/opt/abc1-phoenix/app`。

导入前只读回查了服务器 VERSION、26 个顶层 Python 模块、网页及 requirements.txt，共 29 个文件，全部与本地源码 SHA-256 一致。初始文件散列记录在 [baseline-security.15.sha256](baseline-security.15.sha256)。

```bash
shasum -a 256 -c docs/baseline-security.15.sha256
```

该清单描述初始导入版本。后续修改通过 Git 提交记录追踪，新的工作树不要求持续匹配旧基线。

本次同时导入原有 19 个回归测试文件和 HTTP 联调脚本，补充仓库说明、忽略规则及持续集成工作流。安全测试夹具中的历史 Telegram 标识替换为合成值，应用导入阶段隔离工作目录和环境变量。Python 3.12 的锁文件来自已有 Ubuntu 部署资料，仅清理了生成注释中的本机路径。应用程序文件保持原始字节。

真实账号资料、任务配置、会话、日志和备份包没有纳入源码仓库。
