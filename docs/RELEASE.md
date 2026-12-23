# V3 发布、接管和恢复

## 从主线到发布包

`VERSION` 是正式版本下限，首次为 `3.0.0`。主线每次合规更新取下限和最高正式标签下一补丁号中的较大者。要发布新次版本，评审时将下限提高到例如 `3.1.0`。只认规范的 `v3.X.Y` 轻量标签。旧产品标签、预发布号和日期均不参与计算。源码开发标识独立，发布包内的 `task_manager/build.json` 提供运行版本和完整 SHA，可通过 `/api/health` 查询。前端用 `/api/session` 返回的同一版本号显示版本。私有开发包 `web/package.json` 的版本不参与发布选择，也不进入制品。离线核对已安装版时直接读 current 中的 build.json，查看远端失败的事件版本为 `unknown`，不能据此判断运行版本。

在 GitHub 托管的 Ubuntu runner 上执行 `.github/workflows/rebuild.yml`。PR 和分支只读，精确检出触发提交。后端做凭据和路径扫描、编译及全套单测，前端执行锁定安装、单测、类型检查、构建和真实回环 HTTP 联调。PR 也会构建并解包验证。只有本仓库 main push 且检查都通过，独立任务才取得 contents 写权限。它校验只读构建输出，创建轻量标签，在草稿中补齐资产后公开中文 Release。没有回写提交或生产凭据。重跑相同 SHA 复用标签，对资产逐项核对，拒绝覆盖冲突。主线串行，已被新提交超越的任务会跳过。若发布中断且 main 没变，重跑整个原工作流，单独重跑某个任务可能使证明来自不同轮次。禁止移动旧标签来修复冲突。

下载 `telegram-task-manager-vX.Y.Z.tar.gz`、`release-manifest.json` 和 `SHA256SUMS`，同目录运行 `sha256sum -c SHA256SUMS` 检查传输。部署还要核对固定仓库、实时 main、最高标签指向、成功的 main push 工作流、同一运行编号和重跑轮次下成功完成的 `V3 release` 与 `V3 receipt <清单 SHA-256>`。只读摘要任务从 Actions API 回读并核对展开后的任务名。PR 和非主线分支也用临时清单执行这个检查，发布任务始终跳过。只有主线发布脚本确认发布后才输出 published，过期跳过、未展开的表达式和仅有摘要任务均不满足部署条件。清单绑定版本、提交、仓库、文件名和包摘要。凭据仅发送到 api.github.com，下载跳转只接受指定 GitHub HTTPS 资产域名。校验独立依赖 GitHub Actions 运行记录，记录缺失、过期或不一致时拒绝自动部署。应保护 main、工作流、发布脚本和标签，限制工作流修改及重跑权限。此机制信任经审查的主线及 GitHub 控制面，无法抵御二者失守。

## 离线验收

按[首页](../README.md)准备临时 Python 3.12 环境和 web/dist，再运行以下命令。安装演练只写临时目录。

```sh
.venv/bin/python -B -m unittest discover -s tests_v3 -p 'test_*.py'
.venv/bin/python -B -m scripts.smoke_http
.venv/bin/python scripts/check_repository.py
DESTDIR="$(mktemp -d)" sh deploy/install.sh
```

`tests_v3/test_release.py` 使用合成包、临时数据、假 GitHub、假服务及假通知器。单测覆盖替换清单、损坏资产、路径及链接、争锁、重复与过期、备份失败、启动异常、断点恢复、手动回退、保留数量和 Bot WAL。不要拿真实会话做测试。尚需在受控 Linux ARM64 环境演练原生 venv、polkit、systemd、Restic/R2、实际 Release 拉取和授权后的账号及 Bot 重连。

### 只读挂载和并发写入

在有 Docker 的隔离环境运行 `sh scripts/test_linux_wal.sh`。首次需要拉取固定摘要的 Python 镜像。脚本仅把预检和建库所需的源码送入容器，挂载全新的临时卷，不映射宿主机目录。准备进程只为这个卷设置属主。断网的写入和读取进程均以 UID 12345 运行，分别使用同一卷的可写、只读挂载。读取进程要求写探针返回 EROFS。用合成数据检查未合并的模式和版本变更、25 次事务中途提交、正常停机、异常退出和缺失 SHM。系统、架构、Python 与 SQLite 版本随结果输出。此项验证 Linux 上的只读挂载行为，实际主机的 systemd 约束和 SQLite 版本仍须单独验收。

在运行实例持有独占锁时，预检要求 WAL 和 SHM 齐备，用 `mode=ro` 和一个显式读事务核对结构、完整性、外键、工作区模式和账号绑定。SQLite 无法读取时停止，禁止改用 immutable。仅在持有共享实例锁且所有日志侧文件均不存在的停机状态下才可只读打开静态主库。如停机后有残留，保全数据库和全部侧文件，先在授权恢复流程中核对，禁止直接删除 WAL 或 SHM、放宽服务权限或跳过预检。

## 独立安装（仅运维阶段）

适用 Ubuntu ARM64、Python 3.12 及 venv、systemd、polkit、util-linux 和已接入既有 R2 仓库的 Restic。先核对原服务 UID、目录、端口、Bot 配置、其他备份定时器和本机单元覆盖项。保留原程序与单元的可回退副本。密钥、接入配置与恢复说明按约定保管在 iCloud 云盘的 `服务器/`，应用状态与快照留在 R2。安装会替换同名模板，先审查差异。不要在未停止原调度或未协调其他项目时更改锁或服务。

1. 沿用 `tgm-v3-live` 用户和组。另建无登录、无 sudo 的系统用户及同名组 `tgm-deploy` 和 `tgm-build`。两个 Telegram 项目在同一台主机上统一创建系统组 `oci-app-deploy`，安装脚本会按需建组并加入 `tgm-deploy`，Notify Hub 必须将它的持锁用户加入同一组，重启相关调度进程使组生效。应用及构建用户不入组。
2. 从**独立审核过的主机工具源码**执行 `sh deploy/install.sh`，安装本身由管理员完成。脚本复制固定代码至 root 管理的 `/usr/local/lib/tgm-v3`，安装单元和 polkit 白名单，创建发布目录，刷新 systemd，不启动服务。普通发布包没有主机脚本。备份通过系统 Python 的隔离模式加载独立安装的标准库快照模块，绝不以 root 导入 current 或虚拟环境。调整备份格式、会话、数据库或配置模块须先人工审核并同步升级独立工具。
3. 两项目共用 `/etc/tmpfiles.d/oci-app-deploy.conf`，内容为 `f /run/lock/oci-app-deploy.lock 0660 root oci-app-deploy -`。按 `systemd-tmpfiles --create /etc/tmpfiles.d/oci-app-deploy.conf` 创建并核验单个普通文件、属主和组。自定义时在 `/etc/tgm-deploy/lock.env` 设绝对路径 `TGM_DEPLOY_LOCK`，同步调整 Notify Hub 的 `/etc/notify-hub-release/lock-path`、两边的 tmpfiles、定时备份调用、单元 ReadWritePaths 及所有手动调用。锁只开放单文件写权限。持锁期间不得替换或删除锁文件。两个项目的部署和所有定时备份必须对同一 inode 用 flock 排他锁，锁覆盖检查、快照、切换、验收和回退。
4. 按[运行说明](rebuild/operations.md)配置 root 私有的 `/etc/tgm-v3-live/app.env` 和可选 `bot.env`。保留 `TGM_ADMIN_USERNAME`、`TGM_ADMIN_PASSWORD`、`TGM_API_ID`、`TGM_API_HASH`、`TGM_CONTROL_BOT_TOKEN`、`TGM_CONTROL_BOT_ADMIN_ID` 等原接口。勿覆盖单元提供的 `TGM_DRAIN_FILE`。原状态目录 `/var/lib/tgm-v3-live` 由 live 用户独占，权限 0700，保留 app.sqlite3、WAL、SHM、.instance.lock、sessions 和 control-bot.session。仅接管已初始化的 live schema 2，旧 schema 按原迁移步骤单独处理。缺失的 Bot 会话先人工核对并恢复。检查 `/etc/abc1-phoenix-backup/recovery.env` 由 root 独占，提供原有 `RESTIC_REPOSITORY`、`RESTIC_PASSWORD`、`AWS_ACCESS_KEY_ID`、`AWS_SECRET_ACCESS_KEY`。
5. 私有仓库把仅限本仓 Contents 和 Actions 读取的令牌放到 `/etc/tgm-deploy/github.token`，属主 root、组 tgm-deploy、0640。不要把该文件或环境传给应用、构建或备份。只授予部署用户模板所列固定单元的 start 和单个 live 单元的 stop 权限。禁止授予任意命令、编辑单元或管理员权限。核对 `systemd-analyze verify`、服务组、polkit 规则和日志访问权限。

## 首发与常规切换

以下为不同操作的独立示例，不要整段执行。使用部署用户，保持干净环境。外部受信调度只需周期性启动 `tgm-v3-pull.service`，每次执行一次，不开公网端口。手工使用自定义锁时须显式传同一变量。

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

### 失败版本的处理

保留严格的就绪检查。任一启用账号状态异常或实际连接断开，或配置了控制 Bot 却未确认在线，都会阻止切换。候选服务在 120 秒内仍不就绪则自动回退。停用的账号不计入就绪条件。先核对网络、会话归属、Bot 身份、Restic 和原服务健康，不要为发版而临时停用异常账号。

默认等待更高的合规版本。确认为瞬态故障、原因已消除且经运维核准后，暂停调度，用部署身份查看 `jq '{highest,failed,pending}' /opt/tgm-v3/state.json`，确认没有未完成恢复。仅在目标仍是同一 main 和标签提交、版本高于已验收版本且本机保有对应失败记录时，可单次执行 `/usr/bin/python3.12 -IB /usr/local/lib/tgm-v3/deploy/entry.py --retry-failed 3.0.1`。首次接管失败还须重新满足停机首发条件。此命令在共享锁内重新拉取、校验、预检和备份，只有全部通过才移除该项失败记录。出错后保留隔离，不要删除状态文件、清空失败列表或设置定时重试。

## 独立恢复

回退只换程序，绝不自动覆盖数据库。数据灾难恢复另行授权，先保全最新状态。Restic 查询时使用原 host 和 `tgm-v3-live` 标签，查看额外的 `tgm-vX.Y.Z` 或 `before-bootstrap` 标签，按快照 ID 恢复至全新隔离目录。用对应版本目录中的 `venv/bin/python -B scripts/backup_v3.py verify <快照目录>` 和 `restore <快照目录> <新目录>`，从该版本根目录运行。旧版已清理时从同标签 Release 和留存的成功 CI 摘要独立核验，重建同哈希 venv。接管前备份使用接管时留存的工具。没有可信来源记录时停止并人工审查。

核对数据库版本、外键、账号与 Bot 会话、任务数、去重记录、unknown、配额和撤回义务。隔离检查通过并获得授权后才允许重新接入。不可同时启动两套使用相同会话的进程。加密客户端的独立上传、下载和密钥保管方式见[运行说明](rebuild/operations.md)。

## 运维验收清单

以下步骤尚需另行授权。先在隔离主机上使用合成工作区、独立测试仓库和禁止真实消息发送的网关演练。实际首发单独安排。禁止把真实会话当作测试数据。记录版本、提交、运行编号、架构、检查结果和时间即可，不要附令牌、下载跳转地址、账号信息、快照内容或原始服务日志。

1. **主机权限与争锁**。核对 `uname -m`、`python3.12 -c 'import sqlite3; print(sqlite3.sqlite_version)'`，安装后检查单元、组和锁。首次生成候选和虚拟环境之前，单元校验可能报告可执行文件不存在，需在候选就绪后复验。两个项目的调度均暂停时，由管理员在测试机执行下列命令。先验证两用户都能单独获取锁，再由管理员持锁，两用户都必须得到冲突码 75。

   ```sh
   systemd-analyze verify /etc/systemd/system/tgm-v3-*.service
   stat -c '%a %U %G %h %d:%i' /run/lock/oci-app-deploy.lock
   id tgm-deploy
   id notify-hub-release
   lock=/run/lock/oci-app-deploy.lock
   for user in tgm-deploy notify-hub-release; do
     runuser -u "$user" -- flock -n "$lock" true || exit 1
     rc=0
     flock -n "$lock" runuser -u "$user" -- flock -n -E 75 "$lock" true || rc=$?
     test "$rc" = 75 || exit 1
   done
   ```

2. **合并后首次下载**。等正式工作流结束，用部署身份执行上面的 `--dry-run`，只接受 `verified`。在 GitHub 比对同一轮次的两个成功作业、清单 SHA-256、轻量标签及 main SHA，确认三项资产都有 digest。将 RUN_ID 设为正式工作流的数字编号，检查 `gh api "repos/dianxiaoerk/telegram-task-manager/actions/runs/$RUN_ID/jobs" --jq '.jobs[] | [.name,.conclusion,.run_attempt,.head_sha]'`。不要输出认证头或签名 URL。
3. **停机接管与预检**。按首发步骤确认原程序停止和实例锁已释放，执行 `--bootstrap`。检查 `systemctl show tgm-v3-live -p User -p MainPID -p ActiveState -p FreezerState`，确认仅一个主进程。`curl -fsS http://127.0.0.1:20228/api/health | jq '{mode,version,commit,ready,draining}'` 须与 `jq '{version,commit}' /opt/tgm-v3/current/task_manager/build.json` 对应，mode 为 live、ready 为真且排空标记已解除。下一次候选准备后，在无并行部署的测试机上，以部署身份持共享锁调用 `flock -n /run/lock/oci-app-deploy.lock systemctl --no-ask-password start tgm-v3-check.service`，核实预检单元以 live 身份和严格只读挂载运行。使用正式授权后的管理界面核对启用账号与控制 Bot 恢复，不发送试验消息。
4. **冻结和回读**。在一终端运行 `watch -n 0.2 systemctl show tgm-v3-live -p FreezerState`，另一个终端以管理员身份执行 `systemctl start tgm-v3-live-backup.service`。检查 `systemctl show tgm-v3-snapshot -p Result -p ExecMainStatus` 和 live 最终状态。复制时间很短，若未捕获冻结过程，使用合成大库复测。仅在隔离测试机注入暂存空间不足，核实快照失败、服务解冻且 current 未变。发现残留冻结，应暂停调度、排除仍在执行的备份，由管理员执行 `systemctl thaw tgm-v3-live.service`，再复验健康。
5. **R2 恢复演练**。仅在受限的独立 Restic 环境执行 `restic -o s3.region=auto snapshots --json --tag tgm-v3-live | jq 'map({id,time,tags})'`。核对当前版本标签和快照时间。选择演练快照 ID，设置 `umask 077`，在独立空目录执行 `restic -o s3.region=auto restore "$SNAPSHOT_ID" --target "$EMPTY_DIR"`。对恢复出的 `var/lib/tgm-v3-live-backup/snapshot` 按上节执行 verify、restore，核对版本与合成账本。远端只读核对和离线恢复通过后再启用两个项目的调度。
