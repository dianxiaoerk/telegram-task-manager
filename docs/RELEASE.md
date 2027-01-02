# V3 发布、接管和恢复

## 从主线到发布包

`VERSION` 是正式版本下限，首次为 `3.0.0`。主线每次合规更新取下限和最高正式标签下一补丁号中的较大者。要发布新次版本，评审时将下限提高到例如 `3.1.0`。只认规范的 `v3.X.Y` 轻量标签。旧产品标签、预发布号和日期均不参与计算。源码开发标识独立，发布包内的 `task_manager/build.json` 提供运行版本和完整 SHA，可通过 `/api/health` 查询。前端用 `/api/session` 返回的同一版本号显示版本。私有开发包 `web/package.json` 的版本不参与发布选择，也不进入制品。离线核对已安装版时直接读 current 中的 build.json，查看远端失败的事件版本为 `unknown`，不能据此判断运行版本。

在 GitHub 托管的 Ubuntu runner 上执行 `.github/workflows/rebuild.yml`。PR 和分支只读，精确检出触发提交。后端做凭据和路径扫描、编译及全套单测，前端执行锁定安装、单测、类型检查、构建和真实回环 HTTP 联调。PR 也会构建并解包验证。只有本仓库 main push 且检查都通过，独立任务才取得 contents 写权限。它校验只读构建输出，创建轻量标签，在草稿中补齐资产后公开中文 Release。没有回写提交或生产凭据。重跑相同 SHA 复用标签，对资产逐项核对，拒绝覆盖冲突。主线串行，已被新提交超越的任务会跳过。若发布中断且 main 没变，重跑整个原工作流，单独重跑某个任务可能使证明来自不同轮次。禁止移动旧标签来修复冲突。

下载 `telegram-task-manager-vX.Y.Z.tar.gz`、`release-manifest.json` 和 `SHA256SUMS`，同目录运行 `sha256sum -c SHA256SUMS` 检查传输。部署还要核对固定仓库、实时 main、最高标签指向、成功的 main push 工作流、同一运行编号和重跑轮次下成功完成的 `V3 release` 与 `V3 receipt <清单 SHA-256>`。只读摘要任务从 Actions API 回读并核对展开后的任务名。PR 和非主线分支也用临时清单执行这个检查，发布任务始终跳过。只有主线发布脚本确认发布后才输出 published，过期跳过、未展开的表达式和仅有摘要任务均不满足部署条件。清单绑定版本、提交、仓库、文件名和包摘要。凭据仅发送到 api.github.com，下载跳转只接受指定 GitHub HTTPS 资产域名。校验独立依赖 GitHub Actions 运行记录，记录缺失、过期或不一致时拒绝自动部署。应保护 main、工作流、发布脚本和标签，限制工作流修改及重跑权限。此机制信任经审查的主线及 GitHub 控制面，无法抵御二者失守。

## 离线验收

按[首页](../README.md)准备临时 Python 3.12 环境和 web/dist，再运行以下命令。

```sh
.venv/bin/python -B -m unittest discover -s tests_v3 -p 'test_*.py'
.venv/bin/python -B -m scripts.smoke_http
.venv/bin/python scripts/check_repository.py
sh -n deploy/install.sh
```

`tests_v3/test_release.py` 使用合成包、临时数据、假 GitHub、假服务及假通知器。单测覆盖替换清单、损坏资产、路径及链接、争锁、重复与过期、备份失败、启动异常、断点恢复、手动回退、保留数量和 Bot WAL。不要拿真实会话做测试。尚需在受控 Linux ARM64 环境演练原生 venv、polkit、systemd、Restic/R2、实际 Release 拉取和授权后的账号及 Bot 重连。

### 只读挂载和并发写入

在有 Docker 的隔离环境运行 `sh scripts/test_linux_wal.sh`。首次需要拉取固定摘要的 Python 镜像。脚本仅把预检和建库所需的源码送入容器，挂载全新的临时卷，不映射宿主机目录。准备进程只为这个卷设置属主。断网的写入和读取进程均以 UID 12345 运行，分别使用同一卷的可写、只读挂载。读取进程要求写探针返回 EROFS。用合成数据检查未合并的模式和版本变更、25 次事务中途提交、正常停机、异常退出和缺失 SHM。系统、架构、Python 与 SQLite 版本随结果输出。此项验证 Linux 上的只读挂载行为，实际主机的 systemd 约束和 SQLite 版本仍须单独验收。

在运行实例持有独占锁时，预检要求 WAL 和 SHM 齐备，用 `mode=ro` 和一个显式读事务核对结构、完整性、外键、工作区模式和账号绑定。SQLite 无法读取时停止，禁止改用 immutable。仅在持有共享实例锁且所有日志侧文件均不存在的停机状态下才可只读打开静态主库。如停机后有残留，保全数据库和全部侧文件，先在授权恢复流程中核对，禁止直接删除 WAL 或 SHM、放宽服务权限或跳过预检。

## 凤凰城已有实例

在主机上先用同一把锁冻结服务并备份原程序、虚拟环境、数据和单元，解冻并核对归档。以 root 从已审核的源码目录执行以下命令。保留已有主服务、环境文件、日备份单元和 Python 虚拟环境。安装脚本将原程序移至 versions/initial，app 改为软链接。

```sh
flock -w 300 /var/lock/tg-ops.lock sh deploy/install.sh
systemctl start tgm-v3-pull.service
systemctl enable --now tgm-v3-pull.timer
```

每半小时检查公开仓库的正式发布。部署和日备份共用 /var/lock/tg-ops.lock，最多等待 300 秒。部署核对主线提交、Actions 成功记录、清单及 SHA-256，依赖锁变化时先由运维更新虚拟环境。空闲时停服，将整个 /var/lib/tgm-v3-live（含数据库、账号和控制机器人会话）归档到 /var/backups/tgm-v3，原子替换 app 后重启，检查版本、提交和 ready。检查失败时自动切回。保留最近五版和五次切换备份。

人工回退前暂停定时器，在 /opt/tgm-v3-test/ops 执行 `flock -w 300 /var/lock/tg-ops.lock python3 -B -m deploy.live --rollback 3.0.1`，首次可选 initial。回退只切换代码，保留期间产生的数据。执行 `systemctl start tgm-v3-pull.service` 恢复最新版，再启动定时器。查看单元日志确认结果。日备份沿用原加密仓库、定时器和保留周期。

## 可选的 NotifyHub 免密入口

### 验收环境

构建前端后，在已安装依赖的 Python 3.12 虚拟环境中运行下列测试。需要本机 Chrome 和 OpenSSL。用例启动临时 HTTPS 回环服务、虚拟 Telegram 和全新浏览器配置，将测试域名映射到随机回环端口并在签发前校验连接地址。此处设置 `E2E_BASE_URL` 只用于关闭 Vite 自动启动。

```sh
. .venv/bin/activate
E2E_BASE_URL=http://127.0.0.1:20225 npm --prefix web run test:e2e -- sso.spec.ts
```

### 发布顺序

1. 记录两端运行版本、提交、回退目录，核对共用部署锁、现有 R2 备份和 iCloud 接入配置备份。仅核对匹配结果。确认 TaskManager 单进程运行于 `127.0.0.1:20228`，NotifyHub 所有任务桥请求均直连，不使用环境代理或跳转。桥凭据必须仅供受信任的 NotifyHub 使用。若有其他读取者或现状不明，先隔离凭据，保持开关关闭。
2. 确认隧道保留公网 Host 和代理标记，不采样正文、Cookie 或鉴权头，关闭登录页的 HTML 注入、缓存和脚本改写。签发只认精确回环 Host、真实回环对端和唯一桥凭据，拒绝代理头（含任意 `CF-*`）、Origin 及 `Sec-Fetch-*`。无需改 Tunnel 规则或迁移数据库。
3. 先发布 TaskManager。在空闲窗口设定 `TGM_PUBLIC_ORIGIN=https://tg.zhangzk.cn`，核实 Secure 生效，按需设 `TGM_SSO_ENABLED=true`，按原流程受控重启。确认健康、版本、旧桥三项只读、密码登录正常，匿名业务 API 返回 401，公网无法签发。重启会清空所有内存票据和网页会话。
4. 再发布 NotifyHub。验证无片段和预抓不会兑换，正常点击只向 `/api/auth/sso/consume` 提交一次，同源 JSON 不超过 256 字节，成功 302 到固定的 `/`。已有有效会话不续期。有效会话总数达到 120 后暂停通过票据新建，为密码登录保留 8 个名额。票据一经提交并通过校验即销毁，失败须重新申请。只记录状态和耗时，不保存链接、票据、摘要或浏览器跟踪。
5. 用 iOS、Android、Desktop 真机分别检查总览、任务和服务目录入口，记录版本、实际浏览器、切换重开、慢网补点、静默拦截及过期重试。验证新旧两端混用和原生 Bot 菜单均能使用干净根地址密码登录。桌面与移动视口模拟不能替代真机。若发现主动预览抢兑，关停免密入口，改为明确点击确认后再启用。

### 撤销和回退

疑似泄漏或越权时先关闭 `TGM_SSO_ENABLED` 并受控重启 TaskManager，立即撤销内存票据和会话。只回退 NotifyHub 无法撤销已发会话。常规回退先暂停两端同步计时器、等待在途部署结束，先退 NotifyHub，再按上文持锁回退 TaskManager 至预检记录的版本。保留实时库和游标，复核健康、匿名拒绝、密码登录、桥读取与任务状态后再恢复同步。
