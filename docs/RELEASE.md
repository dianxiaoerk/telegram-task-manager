# V3 发布、接管和恢复

## 从主线到发布包

`VERSION` 是正式版本下限，首次为 `3.0.0`。主线每次合规更新取下限和最高正式标签下一补丁号中的较大者。要发布新次版本，评审时将下限提高到例如 `3.1.0`。只认规范的 `v3.X.Y` 轻量标签。旧产品标签、预发布号和日期均不参与计算。源码开发标识独立，发布包内的 `task_manager/build.json` 提供运行版本和完整 SHA，可通过 `/api/health` 查询。

在 GitHub 托管的 Ubuntu runner 上执行 `.github/workflows/rebuild.yml`。PR 和分支只读，精确检出触发提交。后端做凭据和路径扫描、编译及全套单测，前端执行锁定安装、单测、类型检查、构建和真实回环 HTTP 联调。PR 也会构建并解包验证。只有本仓库 main push 且检查都通过，独立任务才取得 contents 写权限。它校验只读构建输出，创建轻量标签，在草稿中补齐资产后公开中文 Release。没有回写提交或生产凭据。重跑相同 SHA 复用标签，对资产逐项核对，拒绝覆盖冲突。主线串行，已被新提交超越的任务会跳过。若发布中断且 main 没变，可重跑原工作流。禁止移动旧标签来修复冲突。

下载 `telegram-task-manager-vX.Y.Z.tar.gz`、`release-manifest.json` 和 `SHA256SUMS`，同目录运行 `sha256sum -c SHA256SUMS` 检查传输。部署还要核对固定仓库、实时 main、最高标签指向、成功的 push 工作流和发布任务名中的清单 SHA-256。清单绑定版本、提交、仓库、文件名和包摘要。凭据仅发送到 api.github.com，下载跳转只接受指定 GitHub HTTPS 资产域名。校验独立依赖 GitHub Actions 运行记录，记录缺失、过期或不一致时拒绝自动部署。应保护 main、工作流、发布脚本和标签，限制工作流修改及重跑权限。此机制信任经审查的主线及 GitHub 控制面，无法抵御二者失守。

## 离线验收

按[首页](../README.md)准备临时 Python 3.12 环境和 web/dist，再运行以下命令。安装演练只写临时目录。

```sh
.venv/bin/python -B -m unittest discover -s tests_v3 -p 'test_*.py'
.venv/bin/python -B -m scripts.smoke_http
.venv/bin/python scripts/check_repository.py
DESTDIR="$(mktemp -d)" sh deploy/install.sh
```

`tests_v3/test_release.py` 使用合成包、临时数据、假 GitHub、假服务及假通知器。单测覆盖替换清单、损坏资产、路径及链接、争锁、重复与过期、备份失败、启动异常、断点恢复、手动回退、保留数量和 Bot WAL。不要拿真实会话做测试。尚需在受控 Linux ARM64 环境演练原生 venv、polkit、systemd、Restic/R2、实际 Release 拉取和授权后的账号及 Bot 重连。

## 独立安装（仅运维阶段）

适用 Ubuntu ARM64、Python 3.12 及 venv、systemd、polkit、util-linux 和已接入既有 R2 仓库的 Restic。先核对原服务 UID、目录、端口、Bot 配置、其他备份定时器和本机单元覆盖项。保留原程序与单元的可回退副本。密钥、接入配置与恢复说明按约定保管在 iCloud 云盘的 `服务器/`，应用状态与快照留在 R2。安装会替换同名模板，先审查差异。不要在未停止原调度或未协调其他项目时更改锁或服务。

1. 沿用 `tgm-v3-live` 用户和组。另建无登录、无 sudo 的系统用户及同名组 `tgm-deploy` 和 `tgm-build`。两个 Telegram 项目在同一台主机上统一创建系统组 `oci-app-deploy`，将各自持锁的服务用户加入，重启相关调度进程使组生效。应用及构建用户不入组。
2. 从**独立审核过的主机工具源码**执行 `sh deploy/install.sh`，安装本身由管理员完成。脚本复制固定代码至 root 管理的 `/usr/local/lib/tgm-v3`，安装单元和 polkit 白名单，创建发布目录，刷新 systemd，不启动服务。普通发布包没有主机脚本。备份通过系统 Python 的隔离模式加载独立安装的标准库快照模块，绝不以 root 导入 current 或虚拟环境。调整备份格式、会话、数据库或配置模块须先人工审核并同步升级独立工具。
3. 两项目共用 `/etc/tmpfiles.d/oci-app-deploy.conf`，内容为 `f /run/lock/oci-app-deploy.lock 0660 root oci-app-deploy -`。按 `systemd-tmpfiles --create /etc/tmpfiles.d/oci-app-deploy.conf` 创建并核验单个普通文件、属主和组。自定义时在 `/etc/tgm-deploy/lock.env` 设绝对路径 `TGM_DEPLOY_LOCK`，同步调整两项目、tmpfiles、单元可写路径及所有手动调用。持锁期间不得替换或删除锁文件。两个项目的部署和所有定时备份必须对同一 inode 用 flock 排他锁，锁覆盖检查、快照、切换、验收和回退。
4. 按[运行说明](rebuild/operations.md)配置 root 私有的 `/etc/tgm-v3-live/app.env` 和可选 `bot.env`。保留 `TGM_ADMIN_USERNAME`、`TGM_ADMIN_PASSWORD`、`TGM_API_ID`、`TGM_API_HASH`、`TGM_CONTROL_BOT_TOKEN`、`TGM_CONTROL_BOT_ADMIN_ID` 等原接口。勿覆盖单元提供的 `TGM_DRAIN_FILE`。原状态目录 `/var/lib/tgm-v3-live` 由 live 用户独占，权限 0700，保留 app.sqlite3、WAL、SHM、.instance.lock、sessions 和 control-bot.session。仅接管已初始化的 live schema 2，旧 schema 按原迁移步骤单独处理。缺失的 Bot 会话先人工核对并恢复。检查 `/etc/abc1-phoenix-backup/recovery.env` 由 root 独占，提供原有 `RESTIC_REPOSITORY`、`RESTIC_PASSWORD`、`AWS_ACCESS_KEY_ID`、`AWS_SECRET_ACCESS_KEY`。
5. 私有仓库把仅限本仓 Contents 和 Actions 读取的令牌放到 `/etc/tgm-deploy/github.token`，属主 root、组 tgm-deploy、0640。不要把该文件或环境传给应用、构建或备份。只授予部署用户模板所列固定单元的 start 和单个 live 单元的 stop 权限。禁止授予任意命令、编辑单元或管理员权限。核对 `systemd-analyze verify`、服务组、polkit 规则和日志访问权限。

## 首发与常规切换

以下命令使用部署用户，保持干净环境。外部受信调度只需周期性启动 `tgm-v3-pull.service`，每次执行一次，不开公网端口。手工使用自定义锁时须显式传同一变量。

```sh
/usr/bin/python3.12 -IB /usr/local/lib/tgm-v3/deploy/entry.py --dry-run
/usr/bin/python3.12 -IB /usr/local/lib/tgm-v3/deploy/entry.py --bootstrap
/usr/bin/python3.12 -IB /usr/local/lib/tgm-v3/deploy/entry.py
/usr/bin/python3.12 -IB /usr/local/lib/tgm-v3/deploy/entry.py --rollback 3.0.0
```

- 模拟运行只取锁、读取本地记录、访问 GitHub 并在内存验证目标，不安装依赖、不停机、不备份。输出 `verified` 才表示有合规候选，`skip` 表示没有更新。
- 首次接管前暂停旧定时器，核验原有完整备份、可回退程序及原服务参数。等工作台、QR 和 Bot 在途操作完结，人工优雅停止旧实例，确认端口及实例锁释放。仅此时执行 `--bootstrap`。它要求没有受管 current，在实例锁内复制停机工作区，校验并上传 R2 后才切换。失败时没有受管旧版可用，会停止候选，须人工恢复原单元和程序，对现有数据复验。首次成功后启用 live 开机自启及 `tgm-v3-live-backup.timer`，再接入外部调度。
- 锁内读取 `/opt/tgm-v3/state.json` 和 GitHub 版本。发布目录为 `/opt/tgm-v3/releases/X.Y.Z`，构建用户按 Python 锁文件 SHA-256 生成 `/var/lib/tgm-v3-venvs/<摘要>`，检查固定哈希与依赖关系。仅 pyaes 允许从锁定的源包构建。应用身份在只读数据挂载下检查环境、导入、数据库完整性、模式和会话归属。失败时检查构建、预检和备份单元日志，人工处理兼容性差异。
- 排空标记暂停新任务、调度、交互和撤回，已接受的任务可以继续。120 秒未空闲则停止本次升级，恢复旧版接收。维护期的实时 Telegram 消息可能错过，选择低峰窗口。定时备份通过外层 flock 再启动快照，部署已持锁时直接同步调用快照单元，内部只取项目备份锁。禁止绕过外层锁单独调度快照单元。冻结只覆盖复制，后续 SQLite 一致化、校验、Restic 上传与 ID 回读均在解冻后。沿用原 host、标签和路径的日 7、周 4、月 6 保留规则。
- 再查 main 和标签后，systemd 停止原实例，在同目录原子替换 current 软链接，再启动新实例。保留数据目录实例锁。回环 20228 验收 live、目标版本、完整 SHA、已启用账号连接、已配置 Bot 在线、根页及深链接、全部 JS/CSS 和图标字节，再做一次备份验收。核对网页原有书签、任务状态、账号和控制 Bot 身份。发布事件只输出应用名、固定事件和版本，可信通知器可监听本机可选 Unix 数据报套接字 `/run/tgm-notify/events.sock` 或订阅 `journalctl -u tgm-v3-pull.service -o cat` 的 JSON 行，处理 deployed、failed、rolled_back、manual_rollback、bootstrap_failed，不转发应用日志或异常详情。未配置外部消息通道。
- 启动或验收失败自动回指旧程序并复验。若有 pending，下次优先恢复。复验仍失败时暂停外部调度，核对数据兼容、锁、current、服务状态和备份，不盲目重试。记录最高成功版本与失败版本，防止重复拉起。保留当前和最近五个成功版本，手动回退只能选择其中已校验的历史版本，回退后须更高版本才能再次自动更新。独立 venv 保留以便恢复，清理前逐项核对保留版本及备份依赖。

## 独立恢复

回退只换程序，绝不自动覆盖数据库。数据灾难恢复另行授权，先保全最新状态。Restic 查询时使用原 host 和 `tgm-v3-live` 标签，查看额外的 `tgm-vX.Y.Z` 或 `before-bootstrap` 标签，按快照 ID 恢复至全新隔离目录。用对应版本目录中的 `venv/bin/python -B scripts/backup_v3.py verify <快照目录>` 和 `restore <快照目录> <新目录>`，从该版本根目录运行。旧版已清理时从同标签 Release 和留存的成功 CI 摘要独立核验，重建同哈希 venv。接管前备份使用接管时留存的工具。没有可信来源记录时停止并人工审查。

核对数据库版本、外键、账号与 Bot 会话、任务数、去重记录、unknown、配额和撤回义务。隔离检查通过并获得授权后才允许重新接入。不可同时启动两套使用相同会话的进程。加密客户端的独立上传、下载和密钥保管方式见[运行说明](rebuild/operations.md)。
