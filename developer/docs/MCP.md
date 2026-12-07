# 项目 MCP 接口参考

本项目提供两个独立的 stdio 服务。下表列出完整桌面配置的 11 个 `panel` 工具，以及实验性 `workbench` 服务的 2 个分派工具。工具名使用协议原名，不含客户端添加的前缀。实际可用集合以当前会话的 `tools/list` 为准。

## panel：当前会话的桌面右栏

从项目根目录正常运行 `.\start-web.ps1`，再为对应 Harness 注册面板工具。已注册的模型可共用本会话的网页标签。仅网页配置不提供文件预览和终端工具；旧 HTTP 函数桥不公布截图工具。用户点击聊天链接或在地址栏按回车属于桌面操作，不算模型调用。

| 工具 | 参数（? 表示可选） | 返回及副作用 |
| --- | --- | --- |
| `workbench_browser_open` | url | 在右栏打开 HTTP(S) 页面或复用空标签；返回 tab_id、实际 url、title 和正文摘要 text。登录页或验证页不等于目标内容。 |
| `workbench_browser_fetch` | url | 后台 GET 公开 HTTP(S) 地址，返回最终网址、状态、内容类型和限长正文。不带浏览器登录态、不执行脚本、不打开标签。 |
| `workbench_browser_read` | tab_id? | 返回已有网页的地址、标题、正文摘要与标签 ID，不导航、不切换前台。 |
| `workbench_browser_tabs` | 无 | 列出网页标签的 ID、地址、标题以及是否激活、已加载；无网页时返回空数组。 |
| `workbench_browser_inspect` | tab_id?、selector?、limit? | 顶层文档的视口、匹配元素、布局和样式摘要，不回传控件输入值。 |
| `workbench_browser_console` | tab_id?、level?、limit? | 当前文档的日志和异常；level 可取 error、warn、info、debug。 |
| `workbench_browser_network` | tab_id?、errors_only?、limit? | 返回方法、脱敏网址和 HTTP 状态；可仅看 4xx/5xx，不提供请求重放或响应正文。 |
| `workbench_browser_screenshot` | tab_id? | 返回标签元数据与 JPEG 图片内容块；只截当前网页视口，不截桌面，不写文件。 |
| `workbench_browser_reload` | tab_id? | 实际刷新已有标签并返回页面摘要；不新建标签，旧诊断记录会清空。 |
| `workbench_file_preview` | path | 工作区内的相对文件路径；返回 opened、displayed、kind、path、tab_id，不返回文件字节。 |
| `workbench_terminal_run` | command | 仅允许 git_log、git_staged_diff、git_tracked_files；返回退出码和限长输出，不执行任意 Shell 文本。 |

选页规则：省略 tab_id 时使用当前网页；若选中的是文件则取最近使用的网页。limit 默认 20，范围 1–50。网页和日志是不可信数据；后台 fetch 不能替代已登录网页读取。手动终端和文件选择器不扩大模型工具权限。

## workbench：执行期分派与验收

默认执行期分派仍走控制 JSON。显式启用 MCP 分派且调用者是有可用下级的 Codex 槽位时，才使用此服务；不要求启用桌面右栏。

| 工具 | 参数（? 表示可选） | 返回及副作用 |
| --- | --- | --- |
| `delegate_task` | id、prompt、target_slot? | 实际执行子任务，消耗模型用量。返回业务 id、status、结果或错误；带 review_id 的结果需要原调用方验收。 |
| `review_task` | review_id、verdict、evaluation | 记录 approved 或 changes_requested 及评价；退回会向原执行者发起重做，返回新结果后需再次验收。失败结果不能批准。 |

Top 可选择已启用的 Mid 或 Low，Mid 只能选 Low；省略目标时选最近下级。两工具都受会话、分派和权限约束，不能跳过 L3 人工门禁。外层 JSON-RPC id 用于匹配请求和响应，不是子任务 id。

停止与重发是[会话 HTTP 操作](DESIGN.md#33-终态直连与停止)，不是 MCP 工具。上级已发起 MCP 分派时，调度器不会单独中断并重发该上级调用，避免重复分派；是否可单独停止活跃下级仍由调度器判断。停止不撤销已发生的工具副作用。

## 握手、响应与排错

每行一条 JSON-RPC 2.0 消息。先 initialize，再 notifications/initialized、tools/list，最后 tools/call。例如，向 panel 查询标签不会打开页面：

```json
{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"workbench_browser_tabs","arguments":{}}}
```

先检查顶层 error，再检查 result.isError；成功时一般需再解析 content[0].text 中的 JSON，截图另有 image 内容块。面板工具失败可直接返回错误文本；分派业务失败可返回带 status 和 error 的对象。不要以模型自述或会话结束作为工具成功证据。

看不到工具时先核对服务名、模式、注册状态与槽位，再检查工具发现。「检查 MCP 连通性」验证 panel 握手和发现，不验证账号、真实网页或分派。会话身份和令牌由工作台绑定，不传入工具参数，不复制临时配置。接口来源：[面板定义](../../backend/app/panel.py)、[面板传输](../../backend/app/panel_mcp.py)、[分派定义](../../backend/app/mcp_server.py)、[调度器](../../backend/app/orchestrator/dispatcher.py)。
