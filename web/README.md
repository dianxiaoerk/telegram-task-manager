# 序 · Telegram 工作台

React + TypeScript + Vite 中文前端。只访问同源 `/api`，没有内置假数据或客户端模拟接口。演示数据由真实后端的虚拟 Telegram 客户端提供。

```sh
cd web
npm ci
npm run dev
```

Vite 只监听 `127.0.0.1:5173`，将 `/api` 转发至 `http://127.0.0.1:20225`。保留原始 Host 和 Origin，使用同源 Cookie 与 session 返回的 CSRF token。生产资源使用 `base: '/'`，`npm run build` 输出 `web/dist/`，由后端在站点根目录同源托管。页面使用 History API，直接打开或刷新 `/tasks`、`/runs` 及其详情路径会返回工作台入口。旧的 `/#/tasks` 等书签会自动转换并保留查询参数。

## 页面与行为

- 概览、任务、账号、运行记录与设置均使用 `docs/rebuild/api.md` 的真实接口。演示环境在登录、固定顶栏、页脚和执行确认中标识。
- 任务使用客户端分页，默认每页 25 项，可选 20 / 25 / 50。API 暂时返回全量，但 DOM 只渲染当前页；筛选支持类型、启停和名称、目标、账号搜索。
- 首次创建可选群组签到、群组抢红包、关键词回复或自定义任务。预设先选账号和对话，再设置规则、试算和确认，默认停用保存。选择对话时按需读取近期群组、频道和机器人，公开群主页转换为 @用户名。
- 编辑器支持步骤编排、时区计划、匹配规则、回复限额与撤回延迟。关闭未保存的编辑器后，可在任务页恢复上一个草稿。刷新、离开页面或开始另一份编辑会清除临时草稿。轮询更新保留输入，版本冲突后可加载最新 revision 并重新确认。
- 只有 sign 可以手动执行：先请求 preview，再使用 token 确认 run。保留所有 warnings；超时重试保留同一 token。每日计划共用当日预留，无计划时每次新确认可以执行。
- sign 的 click 前必须有同次发送，界面说明私聊 Bot、reply_to 和唯一回调按钮边界。monitor / reply 使用事件，试算不触发执行；demo 可投递带 sender 与消息 ID 的虚拟事件。重复按钮保留，交由后端判断歧义。
- submitted 始终显示“已提交”，不会伪装成成功。执行详情展示 actions，queued / running 可确认取消尚未发出的动作。
- 演示扫码请求真实 QR API 并轮询模拟完成，不生成二维码。正式模式才按需加载 qrcode，从 API 返回的完整 URL 在本地生成图像，支持二步验证、取消和过期。没有外部二维码服务。
- 账号支持虚拟账号创建、重命名、启停与删除保护。设置只读实际 capabilities，未开放能力明确列在“后续能力”，不提供无效按钮。
- 页面可见时每 4 秒轮询读接口；隐藏时取消读请求与定时器。使用 AbortController 和实体标识防止旧响应覆盖。写入禁止双击，表单保留就近错误。
- 手机四项底栏：概览、任务、账号、更多（记录、设置、退出）。桌面任务详情侧栏；窄屏全宽详情。控件触控面积至少 44px，支持标签、键盘、dialog 焦点约束与恢复、Escape、reduced-motion 与 safe-area。

## 验证

```sh
npm run typecheck
npm test
npm run build
npm run test:e2e
```

单元测试涵盖参数边界、撤回 0 / 小数、按钮歧义保留、CSRF、错误码、请求取消、迟到响应、双击互斥，以及 1000 项列表仅渲染当前页。

E2E 使用本机 Chrome `channel: 'chrome'`，无需下载浏览器。需要已经运行的 **demo** 后端 `127.0.0.1:20225`；套件首先校验 `/api/health` 的模式，真实走 Vite proxy，不拦截或 mock API。测试会在演示库创建前缀为 E2E 的合成账号、任务、消息和执行，以及模拟扫码账号。

覆盖桌面与手机的 demo 登录、新建、编辑、真实 revision 冲突、启停、preview / run、逐动作、sender 试算与事件、立即撤回配置、删除保护、模拟扫码、375px / 横屏无溢出、四项导航和 reduced-motion。截图位于 `web/test-results/`。可通过 `E2E_BASE_URL` 指定同一台机器上真实后端托管的前端地址；默认 `127.0.0.1:5173`。

依赖从 npm registry 实际安装，`package.json` 使用精确版本，完整依赖与 integrity 固定在 `package-lock.json`。不需要访问生产或真实 Telegram。
