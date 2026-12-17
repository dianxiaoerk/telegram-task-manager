# 新版 API 约定

路径均以 /api 开头。成功直接返回对象，列表为 {items:[...]}。失败为 {error:{code,message,fields?}}。时间为 UTC ISO8601。写入需 cookie + X-CSRF-Token，登录同样检查 Origin。只有 code 为 conflict 或 revision_conflict 的 409 表示需要刷新版本，gateway_rejected 表示动作被拒绝，可修正输入后重试。

- GET /session → {authenticated,csrf_token?,user?:{username},mode,version}
- POST /auth/login {username,password} → session；POST /auth/demo → session（仅 demo）；POST /auth/logout → {ok:true}
- GET /overview → {stats:{total_tasks,enabled_tasks,online_accounts,today_runs,success_runs,attention_runs},recent_runs:[Run],upcoming:[Task],mode}
- GET /accounts → {items:[Account]}；POST /accounts/demo {name} → Account
- PATCH /accounts/{id} {revision,enabled?,name?} → Account；DELETE /accounts/{id} {revision} → {ok:true}，有关联任务、执行中动作或未完成撤回时拒绝。相同账号重新登录后 revision 继续递增。
- POST /accounts/qr → {id,status,url?,expires_at}；GET /accounts/qr/{id} 同结构；POST /accounts/qr/{id}/password {password}；DELETE /accounts/qr/{id}。挑战属于当前 session，demo 是明确模拟登录。
- GET /tasks → {items:[Task]}；POST /tasks TaskDraft → Task；PATCH /tasks/{id} {revision,...TaskDraft} → Task；DELETE /tasks/{id} {revision} → {ok:true}
- POST /tasks/{id}/preview {revision} → {token,expires_at,task:Task,warnings:[string]}
- POST /tasks/{id}/run {revision,token} → {run:Run}，同 token 重复返回原 run。首次使用检查任务版本、账号版本和连接世代，账号重连后需重新预览。
- POST /tasks/{id}/simulate {text,buttons:[string],sender?} → {matched,reasons:[string],selected_button?}，只读试算
- GET /runs?task_id=&status=&limit=50&before= → {items:[Run],next_cursor?}；GET /runs/{id} → {run:Run,actions:[Action],retractions:[Retraction]}；POST /runs/{id}/cancel → Run
- POST /demo/events {task_id,text,buttons:[string],message_id?} → {matched,run?:Run}，仅虚拟客户端
- GET /settings → {mode,timezone,telegram_configured,capabilities:{qr_login,live_execution,ai,bot_management,backup},storage:{engine:'sqlite',schema_version:2}}
- GET /health → {status:'ok',version,mode}

TaskDraft = {name,kind:'sign'|'monitor'|'reply',account_id,target,enabled,schedule:{time,timezone}|null,steps:[{type:'send',text}|{type:'wait',seconds}|{type:'click',text}],match:{include:[string],exclude:[string],buttons:[string],sender:string|null},reply:{text,daily_limit,retract_after:number|null}}。

Task = TaskDraft + {id,revision,created_at,updated_at,last_run?:Run|null,next_run_at?:string|null}。

Account = {id,name,username,enabled,status:'online'|'offline'|'connecting'|'error',revision,created_at,updated_at,mode:'demo'|'live'}。

Run = {id,task_id,task_name,account_id,account_name,target,kind,trigger:'manual'|'schedule'|'event',status:'queued'|'running'|'submitted'|'succeeded'|'failed'|'cancelled'|'unknown',reason,created_at,started_at,finished_at,task_revision}。M1 执行器只写到 submitted；succeeded 预留给未来可信回执流程，目前没有 HTTP 结果接收入口。

Action = {id,run_id,step_index,type,status,created_at,finished_at,message_id?,reason}，不暴露真实回调。

Retraction = {status:'pending'|'deleting'|'failed'|'done'|'unknown',reason,message_id,due_at,finished_at}。仅关联本次 reply 的已保存发送结果，不返回事件正文或内部快照。

POST /tasks 支持可选 Idempotency-Key 请求头，值为 8 至 128 个 ASCII 字母、数字、下划线或连字符。界面为每份预览复用该标识，相同标识和规范化内容返回同一个任务，并发创建也只写入一次。标识已用于不同内容时返回 409 idempotency_mismatch，任务已删除时返回 410 task_deleted。删除不会让迟到重试重新创建任务。未携带该头的调用继续按每次请求创建。

请求体上限为 2 MiB，可容纳合法的 20 步多语言任务。队列已满时手动与计划请求返回 429 queue_full，标识保留供稍后重试。消息事件超限时返回可查阅的 cancelled 执行及原因。

next_run_at 使用与执行器一致的日期预留和时区规则。任务列表与概览批量查询预留和最近执行，已消耗当天计划的任务显示下一可用日期。
