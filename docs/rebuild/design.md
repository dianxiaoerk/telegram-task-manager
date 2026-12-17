# Telegram Task Manager 新版设计

日期：2026-12-16。用户已授权直接开始重写；以下细节是实现选择，随验收更新。

## 目标与交付

重新实现适合日常使用的 Telegram 自动化工作台，优先保证任务可解释、及时反馈、手机可用，以及停用、并发、断线和重启时的正确行为。旧代码只提供功能与故障案例，不迁移旧数据，不兼容旧 API。

完整产品覆盖多账号、定时签到、消息触发领取、个人回复、执行记录、参与结果、Bot 管理、可选 AI 和备份恢复。分阶段实现，每阶段必须可运行验证。第一阶段交付任务中心、账号连接流程、签到/监听/回复统一模型、持久执行、演示客户端、真实 Telegram 适配边界和响应式网页。复杂领取答题、Bot、AI 和 R2 运维集成逐项追踪，不用占位按钮冒充已完成。

## 选型

- 继续修补旧单文件应用：会继承全局状态与交互竞态，不适合新基础。
- 全 TypeScript：统一语言，但需要重新验证 Telegram 客户端。
- 选择 Python 异步服务 + SQLite + React/TypeScript：Telethon 接入 Telegram，aiohttp 提供 HTTP，Vite 构建静态前端，同一服务托管。不引入 Redis、独立队列或微服务。Python >=3.12，后端使用标准库 unittest。

SQLite 使用单应用连接、显式事务、外键、WAL、FULL synchronous 和实例锁。事务内不等待网络。记录实际列表耗时和前端包体，不以更换框架代替性能验证。

## 交互

中文优先。桌面左侧导航、任务列表和详情侧栏；手机底部四项导航和全宽详情。偏暖浅背景、深色文字、蓝色主操作、SVG 图标，系统字体，无远程字体依赖。筛选和搜索、明确的任务编辑表单、保存预览、执行确认和逐动作记录构成操作闭环。所有按钮有等待/失败反馈，错误就近展示，弹层支持焦点和 Escape。触控 >=44px，支持键盘、reduced-motion，手机无横向溢出。

启停只更新 enabled 并检查 revision。手动执行先生成单次短期 token，显示账号、目标、动作和风险；重复提交同 token 返回原执行，旧 token 不执行新配置。RPC 返回仅为 submitted，不宣称签到或中奖成功。界面明确区分 queued/running/submitted/succeeded/failed/cancelled/unknown。

## 数据与执行

Task 包含 id/name/kind/account_id/target/enabled/schedule/steps/match/reply/revision/timestamps。kind 为 sign/monitor/reply；schedule 为 time + IANA timezone 或 null；steps 为 send/wait/click。match 包含正文包含/排除、按钮文字和明确发送者；reply 为文本、每日上限和可选撤回秒数。输入严格白名单验证，修改携带 revision。

执行预留、动作意图、事件去重、结果与撤回义务均保存在 SQLite。一事务预留唯一执行键；每次发送/点击前复核任务版本、enabled、账号状态和连接世代，再落盘动作意图。每次 wait、排队和网络解析后复核；停用/编辑取消尚未发出的动作，已在网络中的动作如实记录。

未知结果不自动重试。启动将遗留 sending/running 标为 unknown，未提交队列仅在配置/连接匹配时恢复。计划键含任务、时区日期与时间，重启不重复。事件按账号/对话/原消息/任务去重，编辑不产生第二次领取/回复，不同账号隔离。同账号同目标串行，其他目标有界并发。

Runtime 唯一拥有客户端；连接和扫码有世代，旧连接完成不能复活停用账号。扫码绑定当前浏览器会话与挑战 id，检查超时、取消和迟到结果。撤回义务持久化，任务删除不删除既有义务，恢复后仅撤回本账号实际发送的消息。

## 运行边界

首阶段单管理员、无公开注册。正式模式必须显式配置管理员密码与 Telegram API；密码 scrypt，HttpOnly/SameSite cookie、CSRF token、同源写入与登录限速。默认 127.0.0.1。demo 使用独立目录与虚拟客户端，UI 始终显示演示标记；正式模式关闭演示接口。日志不输出密钥、session、回调或全文消息，静态路由不暴露数据。导入无文件或网络副作用。

新目录 task_manager/、web/、tests_v3/、docs/rebuild/；启动 python -m task_manager --demo，端口 20225。旧源码留作参考，生产切换单独授权。退出先停止调度和新执行，再等待执行、保留不确定结果、关闭扫码/账号/HTTP/数据库、释放实例锁；部分启动失败同样清理。

长期应用状态备份使用 Cloudflare R2；密钥、必要接入配置和文档使用 iCloud 服务器/。演示数据是可重建工作副本。
