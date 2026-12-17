# 新版 API 约定

路径均以 /api 开头。成功直接返回对象，列表为 {items:[...]}。失败为 {error:{code,message,fields?}}；409 冲突、401/403 鉴权、422 验证。时间为 UTC ISO8601。写入需 cookie + X-CSRF-Token；登录例外但同样检查 Origin。

- GET /session → {authenticated,csrf_token?,user?:{username},mode,version}
- POST /auth/login {username,password} → session；POST /auth/demo → session（仅 demo）；POST /auth/logout → {ok:true}
- GET /overview → {stats:{total_tasks,enabled_tasks,online_accounts,today_runs,success_runs,attention_runs},recent_runs:[Run],upcoming:[Task],mode}
- GET /accounts → {items:[Account]}；POST /accounts/demo {name} → Account
- PATCH /accounts/{id} {revision,enabled?,name?} → Account；DELETE /accounts/{id} {revision} → {ok:true}（有关联任务拒绝）
- POST /accounts/qr → {id,status,url?,expires_at}；GET /accounts/qr/{id} 同结构；POST /accounts/qr/{id}/password {password}；DELETE /accounts/qr/{id}。挑战属于当前 session，demo 是明确模拟登录。
- GET /tasks → {items:[Task]}；POST /tasks TaskDraft → Task；PATCH /tasks/{id} {revision,...TaskDraft} → Task；DELETE /tasks/{id} {revision} → {ok:true}
- POST /tasks/{id}/preview {revision} → {token,expires_at,task:Task,warnings:[string]}
- POST /tasks/{id}/run {revision,token} → {run:Run}；同 token 重复返回原 run，旧版本/停用/离线拒绝
- POST /tasks/{id}/simulate {text,buttons:[string],sender?} → {matched,reasons:[string],selected_button?}，只读试算
- GET /runs?task_id=&status=&limit=50&before= → {items:[Run],next_cursor?}；GET /runs/{id} → {run:Run,actions:[Action]}；POST /runs/{id}/cancel → Run
- POST /demo/events {task_id,text,buttons:[string],message_id?} → {matched,run?:Run}，仅虚拟客户端
- GET /settings → {mode,timezone,telegram_configured,capabilities:{qr_login,live_execution,ai,bot_management,backup},storage:{engine:'sqlite',schema_version:1}}
- GET /health → {status:'ok',version,mode}

TaskDraft = {name,kind:'sign'|'monitor'|'reply',account_id,target,enabled,schedule:{time,timezone}|null,steps:[{type:'send',text}|{type:'wait',seconds}|{type:'click',text}],match:{include:[string],exclude:[string],buttons:[string],sender:string|null},reply:{text,daily_limit,retract_after:number|null}}。

Task = TaskDraft + {id,revision,created_at,updated_at,last_run?:Run|null,next_run_at?:string|null}。

Account = {id,name,username,enabled,status:'online'|'offline'|'connecting'|'error',revision,created_at,updated_at,mode:'demo'|'live'}。

Run = {id,task_id,task_name,account_id,account_name,target,kind,trigger:'manual'|'schedule'|'event',status:'queued'|'running'|'submitted'|'succeeded'|'failed'|'cancelled'|'unknown',reason,created_at,started_at,finished_at,task_revision}。

Action = {id,run_id,step_index,type,status,created_at,finished_at,message_id?,reason}，不暴露真实回调。
