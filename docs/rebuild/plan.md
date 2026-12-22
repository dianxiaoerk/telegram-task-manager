# 新版工作台实施计划

> 用户已授权直接开始。主代理整合、独立子任务并行和最终独立审查，无额外批准步骤。

**Goal:** 可本机启动的响应式工作台与可验证取消、去重、版本冲突和重启的执行内核。

**Architecture:** Python 异步单服务持有资源，SQLite 保存业务事实，React/TypeScript 经新 API 访问。

**Tech Stack:** Python >=3.12、aiohttp、Telethon、SQLite、React、TypeScript、Vite。

**Spec:** [design.md](design.md) 与 [api.md](api.md)。

## 约束

不访问生产，不接真实账号，不迁移旧数据；导入无副作用。动作前持久意图，未知不重放，等待后复核。写入鉴权、CSRF、同源和版本检查。触控 >=44px、键盘和移动端可用。

## 实施

- [x] 1. models/store：严格验证、事务账号/任务/执行/动作/配额/撤回账本、版本与唯一执行键；tests_v3/test_store.py 验证持久化、冲突与故障。
- [x] 2. gateway/engine/runtime：虚拟与 Telethon 适配、连接世代、持久预留、等待后取消、事件去重、计划键、恢复与关闭；tests_v3/test_engine.py 用受控客户端验证。
- [x] 3. config/auth/api/main/demo：独立装配、cookie/CSRF、确认 token、扫码归属、演示与静态路由；tests_v3/test_api.py 真实 HTTP 验证。
- [x] 4. web/：概览、任务、账号、记录、设置，编辑、试算、确认和错误反馈；桌面/手机浏览器操作、TypeScript 与构建通过。
- [x] 5. 新旧回归、性能与仓库检查、独立审查，更新 README、覆盖与 HANDOFF。

## 重点验收

1. wait/排队期间停用、编辑与取消，没有后续发送。
2. 重复事件、消息编辑、同 token 双击只产生一次执行。
3. 写盘失败与请求超时不重发；重启保留 unknown。
4. 扫码挑战归属独立，迟到响应不覆盖当前对象。
5. 任务删除/重启不丢撤回义务，配额与账号隔离。
