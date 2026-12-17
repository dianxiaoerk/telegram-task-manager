# 实现内部接口（并行任务共同契约）

所有 dict 使用 api.md 的 snake_case 字段。业务包名 task_manager。无导入副作用。

## models.py

- VERSION = '3.0.0-dev.1'
- DomainError(code: str, message: str, status: int = 422, fields: dict | None = None)，公开 code/message/status/fields。
- utcnow() -> str，UTC ISO 字符串；new_id() -> str。
- validate_task(data: dict) -> dict，补齐 TaskDraft 默认值，拒绝未知字段与非法类型。
- match_message(task: dict, text: str, buttons: list[str], sender: str | None = None) -> dict，matched/reasons/selected_button，纯函数，唯一按钮精确匹配；只在一个候选匹配时 selected_button 非空。

## store.py（同步短事务，单连接 RLock，实例锁由 Runtime 持有）

Store(path: str | Path) 打开并初始化，close()。每次操作事务提交后返回独立 dict，无共享可变缓存。

- create_account(name, username='', mode='demo', account_id=None, session_path=None) -> Account
- list_accounts() / get_account(id)；内部 get_account 含 session_path，API 必须删除它；列表也遵守这点。
- update_account(id, revision:int, patch:dict) -> Account；只接受 name/enabled。
- set_account_status(id, status:str) -> Account，不改配置 revision。
- delete_account(id, revision:int)，有关联任务则 409。
- create_task(payload:dict) -> Task；list_tasks()；get_task(id)；update_task(id,revision,patch)；delete_task(id,revision)。
- reserve_run(task_id, task_revision:int, key:str, trigger:str, event:dict|None=None) -> (Run,bool_created)。同 key 返回原 Run；事务内验证当前 task enabled、revision 和 account enabled；原任务快照与账号版本写入内部 run。
- get_run(id) -> Run，内部包含 snapshot:TaskDraft、event:dict|None、account_revision:int、dedup_key；API 隐去这些。
- latest_runs_by_task() -> dict[str, Run]，一次查询返回每个任务最新执行记录；没有记录的任务不出现在映射中，供任务列表和概览避免逐任务查询。
- list_runs(task_id=None,status=None,limit=50,before=None) -> list[Run]；稳定倒序游标 before 为 Run id。
- set_run_status(id,status,reason='') -> Run；running 设置 started_at，终态设置 finished_at；终态不可被旧 worker 覆盖。submitted 是可转 succeeded 的终态，无自动重跑。
- begin_action(run_id,step_index:int,type:str) -> Action（含 created bool）；唯一 run/step_index。先落盘 sending，写入失败抛异常。
- finish_action(id,status,reason='',message_id=None) -> Action；list_actions(run_id)。
- recover_runs() -> dict：running 或有 sending 意图变 unknown；无动作 queued 返回 queued id 列表，sending actions 同步 unknown。
- reserve_quota(task_id,account_id,day:str,limit:int,key:str) -> bool；同 key 幂等，额度满返回 false。
- add_retraction(account_id,target,message_id:int,due_at:str) -> dict；due_retractions(now:str) -> list[dict]；finish_retraction(id,status,reason='')。done/unknown 不再自动重复；pending/failed 在同账号恢复后可重试，但网络结果不确定为 unknown。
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

FakeGateway(simulation_delay=0.05)：calls:list[dict]；connect 启用虚拟客户端；不访问 Telegram；send/click/delete 记录 calls；可供测试子类阻塞/抛错。

TelethonGateway(api_id:int,api_hash:str,session_dir:Path,event_handler=None)：lazy import Telethon。connect 使用 account.session_path 或 session_dir/id；未授权拒绝，不自动验证码登录。event_handler(account_id,event:dict) async，其中 event 为 {target:str,message_id:int,text:str,buttons:[str],sender:str|None,edited:bool}，NewMessage/MessageEdited 都接入。不得日志输出正文或秘密。

真实扫码独立 QrManager(gateway,store)（可由主代理实现）；gateway 提供 create_qr(owner:str)->dict, get_qr(owner,id)->dict, qr_password(owner,id,password)->dict, cancel_qr(owner,id)->None。owner 强校验。状态 waiting/password/connected/expired/cancelled/error；结果 dict 含 id/status/expires_at/url?/account_id?。完成后把授权 client 交给 gateway 并建立 store account；取消和迟到登录必须清理临时 client/session。

## engine.py（主代理）

Engine(store,gateway,concurrency=4)，start()/close()，enqueue(task_id,revision,key,trigger,event=None)->Run，cancel(run_id)->Run，handle_event(account_id,event)->list[Run]。Engine 通过 store.get_run 读取不可变 snapshot，但每步复核 live task/account/generation；动作 intent 先于网络调用；未知不重试。每次 await 之后复核。
