# 本地 Top → Low 分派试点

从 `src` 目录用 PowerShell 启动：

```powershell
$env:WORKBENCH_A2A_LOW = '1'
.\start-web.ps1
```

默认关闭。关闭工作台后运行 `Remove-Item Env:WORKBENCH_A2A_LOW`，再启动即恢复原分派；无需迁移数据库。开关在启动时读取。切换前先结束当前任务。

本试点使用 A2A 0.3 JSON-RPC 的 `message/send` 和直接 Message 响应，仅用于同一工作台进程中的 Top → Low 执行分派。HTTP 经过已有的本机监听端口及鉴权中间件，调用按会话和一次性消息标识绑定。已经批准的工作区、附件和权限留在核心，不从请求载入。传输失败不会自动降级重派。Low 的响应不是 Top 的审批结论。

没有新增独立 Agent 进程、公开发现、远程接入、A2A 流式订阅或 ACP。前端的实时事件继续由原运行时产生，通过原 WebSocket 和历史接口展示；其他槽位、直接提问与面板工具不改。测试使用脚本化 Agent，不消耗模型额度。

验证：`python -m pytest -q developer/tests/backend/test_a2a_low.py`。
