# 新版 API 约定

路径均以 /api 开头。成功直接返回对象，列表为 {items:[...]}。失败为 {error:{code,message,fields?}}。时间为 UTC ISO8601。写入需 cookie + X-CSRF-Token，登录同样检查 Origin。只有 code 为 conflict 或 revision_conflict 的 409 表示需要刷新版本，gateway_rejected 表示动作被拒绝，可修正输入后重试。

- GET /session → {authenticated,csrf_token?,user?:{username},mode,version}
- POST /auth/login {username,password} → session；POST /auth/demo → session（仅 demo）；POST /auth/logout → {ok:true}
- GET /overview → {stats:{total_tasks,enabled_tasks,online_accounts,today_runs,success_runs,attention_runs},recent_runs:[Run],upcoming:[Task],mode}
- GET /accounts → {items:[Account]}；POST /accounts/demo {name} → Account
- GET /accounts/{id}/dialogs → `{items: Array<{id:string,title:string,kind:'group'|'channel'|'bot',username:string}>, truncated:boolean}`。仅登录管理员可用，无需请求体。用户打开选择器时按需加载，切换账号后丢弃旧列表和迟到响应。将选中的 `id` 原样作为任务 `target`，保留带类型的字符串编号。`username` 为空串或不含 `@` 前缀。
  - 仅使用已启用账号的现有在线连接，按 Telegram 会话顺序（含置顶）检查最近 100 个会话。只列出已加入的群、超级群、频道及机器人，不返回普通私聊、消息、手机号或访问凭据。筛选前的会话总数超过 100 时 `truncated=true`，此时列表可能为空。demo 提供 3 个合成群和 1 个机器人，可用于创建任务和模拟事件。
  - 登录失效返回 401，账号不存在返回 404。停用或离线返回 409 `account_offline`，读取期间账号或连接变化返回 409 `account_changed`。Telegram 授权或权限不足返回 403 `dialogs_forbidden`，同一连接已有读取请求或 Telegram 限流分别返回 429 `dialogs_busy`、`dialogs_rate_limited`。上游读取失败返回 502 `dialogs_unavailable`，超时（8 秒）返回 504 `dialogs_timeout`。
- PATCH /accounts/{id} {revision,enabled?,name?} → Account；DELETE /accounts/{id} {revision} → {ok:true}，有关联任务、执行中动作或未完成撤回时拒绝。相同账号重新登录后 revision 继续递增。
- POST /accounts/qr → {id,status,url?,expires_at}；GET /accounts/qr/{id} 同结构；POST /accounts/qr/{id}/password {password}；DELETE /accounts/qr/{id}。挑战属于当前 session，demo 是明确模拟登录。
- GET /tasks → {items:[Task]}；POST /tasks TaskDraft → Task；PATCH /tasks/{id} {revision,...TaskDraft} → Task；DELETE /tasks/{id} {revision} → {ok:true}
- POST /tasks/{id}/preview {revision} → {token,expires_at,task:Task,warnings:[string]}
- POST /tasks/{id}/run {revision,token} → {run:Run}，同 token 重复返回原 run。首次使用检查任务版本、账号版本和连接世代，账号重连后需重新预览。
- POST /tasks/simulate {match,text,buttons:[string],sender?} → {matched,reasons:[string],selected_button?}。预览时用未保存的条件试算，复用执行器的匹配函数。试算只校验文本、发送者标识与按钮标签，不访问 Telegram 或写入任务。
- POST /tasks/simulate-quiz {text,buttons:[string]} → {selected_button:string|null,reply_text:string|null}。本地识别算式和明确的选数字提示。有按钮时仅返回唯一匹配的原样选项。无按钮时按私聊规则返回可精确表示的数字回复。不确定时两项均为 null。
- POST /tasks/{id}/simulate {text,buttons:[string],sender?} → {matched,reasons:[string],selected_button?}，只读试算。发送者按保存后的标识比对。签到含点击步骤时，正式模式在创建或修改动作及目标时要求目标为私聊机器人。
- POST /tasks/{id}/message-sample {link} → {text,buttons:[string],sender:string|null}。用已连接的任务账号读取目标对话中的一条 Telegram 消息，供匹配试算填写表单。支持公开、私有及话题消息的 t.me 链接。此接口仅在正式模式可用，只读取消息样本。
- GET /runs?task_id=&status=&limit=50&before= → {items:[Run],next_cursor?}；GET /runs/{id} → {run:Run,actions:[Action],retractions:[Retraction]}；POST /runs/{id}/cancel → Run
- POST /demo/events {task_id,text,buttons:[string],sender?,message_id?,entry?,quiz?:{text,buttons:[string]}} → {matched,run?:Run}。仅演示环境可投递。quiz 和 auto 模式可模拟群内链接（entry=start，默认）、群回调返回启动链接（callback_start）、群回调后机器人主动私聊（callback_dm，含开始验证、编辑题目和最终领取）、直接返回领取结果（callback_direct）及点击后无回执（callback_silent）。省略 quiz 时使用示例选择题，直接模式可传入 quiz 模拟点击后的数字验证。小程序仅模拟确认，不访问外部站点。
- GET /runs/pending-apps → {items:[{run_id,task_name}]}。有待确认入口时，GET /runs/{id} 包含 mini_app {request_id,run_id,task_name,origin,bot,username,telegram,expires_at,opening}。适用的群活动另有 source_url。
- POST /runs/{id}/open-app {request_id} → {url}。仅经管理员明确确认后返回一次。确认保留 5 分钟，任务或账号失效、活动按钮变化、过期、服务重启时停止。启动参数和 WebView 地址只在内存中处理。
- GET /settings → {mode,timezone,telegram_configured,ai:{configured,host,model,timeout,vision},capabilities:{qr_login,live_execution,ai,bot_management,backup},storage:{engine:'sqlite',schema_version:2}}
- POST /ai/test {kind:'text'|'vision'} → {ok,elapsed_ms}。服务端固定的合成单选题，使用当前服务额度。
- GET /health → {status:'ok',version,mode}

TaskDraft = {name,kind:'sign'|'monitor'|'reply',account_id,target,enabled,schedule:{time,timezone}|null,steps:[{type:'send',text}|{type:'wait',seconds,max_seconds?}|{type:'click',text,activity?,packet?,delay_seconds?,delay_max_seconds?}],match:{button_mode?:'exact'|'contains',include:[string],exclude:[string],buttons:[string],sender:string|null},reply:{text,daily_limit,retract_after:number|null}}。

可选的 max_seconds 指定随机等待上限，须满足 0 ≤ seconds ≤ max_seconds ≤ 3600，所有等待按上限合计最多 7200 秒。未传时为固定等待。packet 仅用于 monitor 最后一个点击步骤，前面只允许等待，按钮须与 match.buttons 中唯一标签相同。格式为 {mode:'quiz'|'mini_app'|'auto',bot,timeout?:5..300,questions?:1..3,private_only?:boolean,join_text?:string,ai?:'off'|'text'|'vision'}。默认等待 30 秒、1 道题、私聊按钮「参与抽奖」、本地算术。正式环境保存时把 bot 绑定到核验过的机器人数字 ID。原有仅点击步骤继续按直接领取执行。

监听的点击步骤可选 activity（red_packet 或 giveaway）。delay_seconds 默认为 0，设置 delay_max_seconds 后在两者之间均匀随机等待，范围 0–300 秒，允许小数，上限不得小于下限。等待计入累计上限，每次命中只抽取一次，等待期间可取消。非零延迟会在运行时间线单独记录等待步骤及本次秒数。旧配置无需迁移。

button_mode 缺省为 exact。新建活动预设使用 contains，要求匹配条件与最后一个点击步骤共用一个关键词，前面仅允许等待。比较时忽略空白和表情变体选择符，在消息中只能命中一个按钮。提交前重新核对来源、任务版本、实际按钮类型及回调数据或链接。人数后缀变化不影响同一入口，多个候选不会择一点击。

直接模式仅跟进原消息可核实的来源机器人，最多等待 15 秒、处理 1 道本地数字题。需要到指定机器人私聊答题时选 quiz 或 auto。match.sender 仅筛选群内发帖者，packet.bot 单独绑定实际出题机器人的 ID。新选 quiz 或 auto 时，编辑器默认勾选「仅在指定机器人私聊答题」（private_only=true）。旧配置未传时仍可响应同一机器人的关联群内题目，群内文本回复需明确要求。发帖来源与指定机器人不同时，总是只在指定机器人私聊答题。

群内 URL 按钮或回调返回的链接须指向已核实机器人的当前用户名或有效别名。支持严格的 t.me/用户名?start=参数 和 HTTPS 写法，保留参数大小写，只发送一次 /start。没有链接时只等待机器人主动私聊。监听在群回调或启动指令发出前就绪，排除历史、转发、其他来源及跨会话回复。timeout 是整轮后续消息的总等待窗口，含最后一题后的领取提示。

同一任务在群主切换验证开关后无需重配。auto 和 quiz 收到直接领取、此前已领、抢完或活动结束的明确回调时立即停止跟进。若仅确认点击或没有回调文字，会继续等待可能晚到的私聊题。仅在群入口已提交且未要求验证、未启动机器人、窗口内没有题目和结果时，按直接提交结束，记为 submitted，不推断已到账。明确要求验证但未能收到可处理的题目时提示核对，不会误判为直接领取。

私聊可通过唯一的「开始验证」「点击答题」等回调进入，跟进新消息及同一条消息的键盘、题文编辑。支持完整数字选项和无键盘的精确算术数字回复。答题后可点击唯一的 join_text 或常用领取回调（如「立即领取」），也可按明确提示复核并回点原群回调一次。收尾后仅等结果，不再答新题。逐位输入、图片验证码、人机或凭据验证需本人处理。mini_app 不答题，auto 可按配置继续到小程序。小程序始终需要确认。接口返回和普通活动结果提示只记录为 submitted，不据此宣称到账或中奖。

签到的发送步骤还支持 {type:'send',choices:[string]}，每步独立随机选择并发送一条，可跨步骤抽到相同内容。choices 包含 2 至 20 条单行消息，每条最多 4096 个字符，与 text 二选一。

Task = TaskDraft + {id,revision,created_at,updated_at,last_run?:Run|null,next_run_at?:string|null}。

Account = {id,name,username,enabled,status:'online'|'offline'|'connecting'|'error',revision,created_at,updated_at,mode:'demo'|'live'}。

Run = {id,task_id,task_name,current_task_name?:string,account_id,account_name,target,kind,trigger:'manual'|'schedule'|'event',status:'queued'|'running'|'submitted'|'succeeded'|'failed'|'cancelled'|'unknown',reason,created_at,started_at,finished_at,task_revision}。task_name 是执行时保存的任务名称，任务仍存在且已改名时同时返回 current_task_name。M1 执行器只写到 submitted；succeeded 预留给未来可信回执流程，目前没有 HTTP 结果接收入口。

已识别用途的群活动运行会返回可选的 activity。参与操作的 submitted 表示已提交，报名与开奖结果以活动回执为准。

Action = {id,run_id,step_index,type,status,created_at,finished_at,message_id?,reason}，不暴露真实回调。

Retraction = {status:'pending'|'deleting'|'failed'|'done'|'unknown',reason,message_id,due_at,finished_at}。仅关联本次 reply 的已保存发送结果，不返回事件正文或内部快照。

POST /tasks 支持可选 Idempotency-Key 请求头，值为 8 至 128 个 ASCII 字母、数字、下划线或连字符。界面为每份预览复用该标识，相同标识和规范化内容返回同一个任务，并发创建也只写入一次。标识已用于不同内容时返回 409 idempotency_mismatch，任务已删除时返回 410 task_deleted。删除不会让迟到重试重新创建任务。未携带该头的调用继续按每次请求创建。

请求体上限为 2 MiB，可容纳合法的 20 步多语言任务。队列已满时手动与计划请求返回 429 queue_full，标识保留供稍后重试。消息事件超限时返回可查阅的 cancelled 执行及原因。

next_run_at 使用与执行器一致的日期预留和时区规则。任务列表与概览批量查询预留和最近执行，已消耗当天计划的任务显示下一可用日期。
