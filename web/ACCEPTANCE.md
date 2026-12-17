# 前端验收记录

日期：2026-12-16。本次源码、依赖、配置、测试和构建改动仅位于 `web/`；未操作 Git。

## 依赖与构建

依赖通过 npm registry 实际安装到 `web/node_modules/`，顶层依赖使用精确版本，`package-lock.json` 为 lockfileVersion 3，并核验顶层版本与锁文件一致。

| 依赖 | 实际安装版本 |
| --- | --- |
| react / react-dom | 19.3.1 |
| typescript | 7.0.2 |
| vite | 8.4.4 |
| lucide-react | 1.93.0 |
| qrcode | 1.5.4 |
| @playwright/test | 1.66.0 |

- `npm run typecheck`：通过，包含应用、配置和测试的严格类型检查。
- `npm test`：4 个测试文件、29 项通过。
- `npm run build`：通过，产物位于 `web/dist/`。
- 本次主 JS：321.71 kB / gzip 99.37 kB；CSS：49.17 kB / gzip 10.39 kB；按需加载的二维码模块：23.34 kB / gzip 8.79 kB。

## 浏览器与真实后端

使用本机 Google Chrome（Playwright `channel: 'chrome'`），实际连接 `127.0.0.1:20225` 的 demo 后端。E2E 首先检查 health.mode，测试没有拦截或 mock API，没有连接生产或真实 Telegram。后端预览服务保持运行。

- Vite `5173` → `/api` proxy → demo `20225`：桌面 / 手机共 6 项通过。
- 最终生产构建由 `20225` 同源托管，运行 `E2E_BASE_URL=http://127.0.0.1:20225 npm run test:e2e`：桌面 / 手机共 6 项通过，最终一轮 16.7 秒。
- 覆盖 demo 登录与 session CSRF、新建、真实 revision 冲突后保留输入并保存、编辑期间轮询不覆盖、启停、preview warnings 后确认 run、submitted 显示与逐动作。
- 覆盖监听任务仅事件触发、带 sender 的试算与虚拟事件、回复 0 秒立即撤回配置、关联任务删除保护、模拟扫码自动完成。
- 覆盖手机 4 项底栏、更多里的设置、375px 与横屏无横向溢出、触控尺寸、Escape、reduced-motion，以及切换页面后标题不被顶栏遮挡。
- 单元测试另验证 1000 项任务只渲染当前页，默认 25 行，可选 20 / 50；错误码、CSRF、迟到响应、外部取消、双击互斥和可见性轮询。

截图位于 `web/test-results/review/`：desktop / mobile 各有 login、overview、tasks、task-detail、task-editor、settings 视口截图。高 DPI 全页截图可能受本机浏览器拼接影响，视觉审阅以此目录的 1× 视口截图为准。可运行 `node tests/capture.mjs` 重新生成。

## 验证边界

真实 Telegram 与真实扫码没有连接或验收；正式扫码由 API 返回 URL，经 qrcode 本地生成，并实现二步验证、取消、过期和错误状态。demo 流程不产生真实二维码。AI、Bot 管理与备份按实际 capabilities 展示于“后续能力”，无占位按钮。

E2E 在演示库中留下带 E2E 名称的合成账号、任务、执行，以及模拟扫码账号，便于追踪和复核。

## 2026-12-17 V3 复核回归

- `npm test`：6 个测试文件、41 项通过。
- `npm run build`：typecheck 和 Vite 生产构建通过。
- `npm run test:e2e`：桌面和手机共 34 项，33 项通过，桌面触屏点按测试按设计跳过。新版冲突合并场景在桌面和手机均通过。
- 测试继续使用隔离 demo 后端与合成数据。完整后端测试结果、产品与架构判断见 [V3 复核记录](../docs/rebuild/review.md)。
