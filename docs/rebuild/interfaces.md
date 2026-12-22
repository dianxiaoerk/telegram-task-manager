# 实现内部接口（并行任务共同契约）

所有 dict 使用 api.md 的 snake_case 字段。业务包名 task_manager。无导入副作用。

## models.py

- VERSION = '3.0.0-dev.1'
- DomainError(code: str, message: str, status: int = 422, fields: dict | None = None)，公开 code/message/status/fields。
- utcnow() -> str，UTC ISO 字符串；new_id() -> str。
- validate_task(data: dict) -> dict，补齐 TaskDraft 默认值，拒绝未知字段与非法类型。
- match_message(task: dict, text: str, buttons: list[str], sender: str | None = None) -> dict，matched/reasons/selected_button，纯函数，唯一按钮精确匹配；只在一个候选匹配时 selected_button 非空。

## store.py（同步短事务，单连接 RLock，实例锁由 Runtime 持有）

Store(path: str | Path, *, mode: str | None = None) 打开并初始化，close()。schema v2 检查完整结构后在事务中迁移合法的 V3 v1。Runtime 传入运行模式，模式不匹配时回滚。每次操作事务提交后返回独立 dict，无共享可变缓存。

- create_account(name, username='', mode='demo', account_id=None, session_path=None) -> Account
- list_accounts() / get_account(id)；内部 get_account 含 session_path，API 必须删除它；列表也遵守这点。
- update_account(id, revision:int, patch:dict) -> Account；只接受 name/enabled。
- set_account_status(id, status:str) -> Account，不改配置 revision。
- delete_account(id, revision:int)，关联任务、queued/running、sending 动作或未完成撤回阻止删除。account_revisions 保留已删除账号的最高版本。
- create_task(payload:dict, *, request:tuple[str,str]|None=None) -> Task，request 为创建标识和规范化内容的摘要。created_task(request) 查询重试结果，标识落盘与创建任务位于同一事务。list_tasks()、get_task(id)、update_task(id,revision,patch)、delete_task(id,revision) 保留。
- reserve_run(task_id, task_revision:int, key:str, trigger:str, event:dict|None=None, *, queue_full=False) -> (Run,bool_created)。同 key 返回原 Run。事务内验证版本、任务和账号启用状态，保存配置快照。超限消息事件落盘为取消记录，其他超限请求不消耗执行键。
- get_run(id) -> Run，内部包含 snapshot:TaskDraft、event:dict|None、account_revision:int、dedup_key；API 隐去这些。
- latest_runs_by_task() -> dict[str, Run]，一次查询返回每个任务最新执行记录；没有记录的任务不出现在映射中，供任务列表和概览避免逐任务查询。
- reserved_sign_keys(keys) -> set[str]，分批读取计划日期键，供下次执行时间投影使用。next_demo_message_id() 在演示工作区中原子递增，跨重启保持唯一。
- list_runs(task_id=None,status=None,limit=50,before=None) -> list[Run]；稳定倒序游标 before 为 Run id。
- set_run_status(id,status,reason='') -> Run；running 设置 started_at，终态设置 finished_at；终态不可被旧 worker 覆盖。submitted 可由受信业务回执转为 succeeded，M1 尚未实现该回执入口，无自动重跑。
- begin_action(run_id,step_index:int,type:str) -> Action（含 created bool）；唯一 run/step_index。先落盘 sending，写入失败抛异常。
- finish_action(id,status,reason='',message_id=None) -> Action；list_actions(run_id)。
- run_retractions(run_id) -> list[dict]，通过该回复动作的账号、目标及返回消息 ID 关联独立撤回状态。
- recover_runs() -> dict：running 或有 sending 意图变 unknown；无动作 queued 返回 queued id 列表，sending actions 同步 unknown。
- reserve_quota(task_id,account_id,day:str,limit:int,key:str) -> bool；同 key 幂等，额度满返回 false。
- add_retraction(account_id,target,message_id:int,due_at:str) -> dict；due_retractions(now:str) -> list[dict]；finish_retraction(id,status,reason='')。done/unknown 不再自动重复；pending/failed 在同账号恢复后可重试，但网络结果不确定为 unknown。
- claim_retraction(id) -> bool，在事务内核对账号启用、到期与 pending/failed 状态后改为 deleting，阻止过期扫描重复领取。
- stats(day_start:str) -> dict，api.md 中 stats 字段。

## backup.py

- `create_snapshot(source_dir, snapshot_dir) -> manifest`：使用 SQLite backup API 复制一致数据库，并复制普通 `sessions/` 文件；目标必须不存在。
- `verify_snapshot(snapshot_dir) -> manifest`：校验清单、文件路径、大小、SHA-256、额外文件和 SQLite 完整性。
- `restore_snapshot(snapshot_dir, destination_dir) -> manifest`：先校验快照，再恢复到不存在的新目录，不覆盖已有数据。

## r2.py

- `R2Config(endpoint, access_key_id, secret_access_key, bucket, prefix='')`：校验 HTTPS endpoint、bucket 和对象前缀。
- `R2Client(config, timeout=30, opener=None).upload_snapshot(snapshot_dir) -> summary`：重新校验快照后显式 PUT 全部对象；`opener` 可注入假传输测试。
- `config_from_env(environ=None) -> R2Config`：读取 `TGM_R2_*` 配置，缺少必填项时拒绝执行。

## gateway.py

Gateway 中所有方法 async：connect(account:dict)、disconnect(account_id)、close()、send(account_id,target,text,reply_to:int|None=None) -> {message_id:int}、click(account_id,target,text,message_id:int|None=None) -> {message_id:int|None}、delete(account_id,target,message_id:int)。

同步方法 is_connected(account_id)->bool，generation(account_id)->int。每次 connect/disconnect 改变 generation，旧连接不得在新世代完成后重新注册。锁和 owner 均封装在 Gateway。send/click 的成功返回只表示 RPC 已返回，不表示业务成功。click 必须刷新原消息，只允许精确文本唯一 callback 按钮，URL 等类型不自动操作。

FakeGateway(simulation_delay=0.05, *, next_message_id=None) 使用可注入的递增消息编号分配器。Runtime 注入持久化分配器。calls 记录已提交动作，演示点击同样要求明确来源和唯一按钮。

TelethonGateway(api_id:int,api_hash:str,session_dir:Path,event_handler=None) 延迟导入 Telethon。正式连接验证 get_me 与 tg_ID 一致，只加载当前工作区中已存在的会话。resolve_target、send、click、delete 核对带类型的固定对话编号。event_handler(account_id,event:dict) 接收 NewMessage 和 MessageEdited，事件含 target、message_id、text、buttons、sender、edited，可附 sender_username。日志隐藏正文和秘密。

QrManager(store,gateway,session_dir,mode='demo') 提供 create(owner)、get(owner,id)、password(owner,id,password)、cancel(owner,id)、cancel_owner(owner) 和 close()。状态包含 waiting/password/connected/expired/cancelled/error，结果含 id、status、expires_at，可含 url 或 account_id。初始化网络等待纳入总期限，发布和清理都核对当前账号绑定。失败挑战仅清理自己拥有的临时资源。

submission_guard(callback, *, task=None, event=None, reply_to_message_id=None) 安装上下文。网关在目标解析和消息刷新后、外部变更前调用 callback，核对最新消息的匹配条件。签到点击的 reply_to_message_id 必须来自本次发送结果。

## engine.py（主代理）

Engine(store,gateway,concurrency=4,retraction_timeout=20,*,max_pending=256) 提供 start(paused=False)、resume()、stop_accepting()、close()，以及 enqueue、cancel、handle_event、tick、retract_due。Runtime 在客户端连接前调用 start(paused=True) 保存早到事件，连接完成后 resume。

execution/dispatch.py 维护按账号与对话排序的有界活动队列。actions.py 负责持久意图、提交和已知结果事务重试。events.py 更新等待中的事件视图，同时保留原始持久记录。retractions.py 独立领取并完成撤回。tasks/schedule.py 的 sign_key、due_key、next_run_at 共用于执行和页面投影。

accounts/ 管理绑定、连接协调、当前目录会话解析、扫码挑战和账号路由，tasks/ 管理配置、创建去重、预览确认和调度投影，runs/ 管理公开记录与详情。api.create_app 和 api.RUNTIME 保留为启动及测试入口。
