# 项目 MCP 接口参考

本项目提供两个独立的 stdio 服务。下表列出完整桌面配置的 32 个 `panel` 工具，以及实验性 `workbench` 服务的 2 个分派工具。工具名使用协议原名，不含客户端添加的前缀。实际可用集合以当前会话的 `tools/list` 为准。

## panel：当前会话的桌面右栏

在项目根目录运行 `.\start-web.ps1`，再为对应 Harness 注册面板工具。已注册的模型可共用本会话的网页标签。仅网页配置不提供文件预览、开发任务和终端工具；旧 HTTP 函数桥不公布截图工具。用户点击聊天链接或在地址栏按回车属于桌面操作，不算模型调用。下表的「目标」均为唯一 CSS selector 或 inspect 返回的 ref，二者不能并用。

| 工具 | 参数（? 表示可选） | 返回及副作用 |
| --- | --- | --- |
| `workbench_browser_open` | url、tab_id? | 指定已有网页标签 ID 时在原标签导航；不存在则报错，不另开标签。省略时新开或复用空标签。返回 tab_id、实际 url、title 和正文摘要 text。 |
| `workbench_browser_fill` | tab_id、目标、value | 仅填写可见、可编辑文本字段；空字符串可清空。不会主动点击、按 Enter 或提交，但页面可能响应 `input` 事件。 |
| `workbench_browser_approve_click` | tab_id、目标、field_ref、expected、scope? | Top 评审槽位绑定当前文档、同作用域文本字段与按钮引用，签发五分钟一次性凭据。不是用户人工审批的替代。 |
| `workbench_browser_click` | tab_id、目标、approval_id?、scope? | 普通点击使用鼠标输入。审批交接必须传 ref=target_ref 及 approval_id；在同一脚本内复核字段并激活目标，避免两次调用间状态变化。需要原生可信指针事件的页面可能不接受此激活。拒绝后不得绕过评审；成功也需独立验证业务结果。 |
| `workbench_browser_wait_for` | tab_id、condition、目标?、expected?、timeout_ms? | 等待 visible/hidden/enabled、text_contains、url_equals 或 value_equals；后面三个传 expected。普通字段核对不回传实际值。默认 5 秒、上限 15 秒；超时返回 matched=false，不重试动作。 |
| `workbench_browser_hover` | tab_id、目标 | 将鼠标移到元素，不点击；可用 wait_for 验证气泡。 |
| `workbench_browser_drag` | tab_id、目标、destination_selector 或 destination_ref、position? | 同作用域内拖动，可在开始后滚动到当前视口外已挂载的落点。before/after/center 指目标框靠前、靠后或中央的位置；实际插入顺序由页面决定。原生 draggable 使用 HTML 拖放事件，其他目标使用指针路径。 |
| `workbench_browser_set_checked` | tab_id、目标、checked | 原生复选框/单选框，已是目标状态则不重复点击。取消单选需选择同组另一项。 |
| `workbench_browser_select_option` | tab_id、目标、value | 在原生单选下拉框中按唯一 option.value 选择；已选中时不重复派发事件。 |
| `workbench_browser_select_multiple` | tab_id、目标、values | 替换原生 select[multiple] 的全部选中值，空数组清空；值缺失、重复、不唯一或需要改变禁用项时拒绝修改。 |
| `workbench_browser_press_key` | tab_id、目标、key、shift? | 聚焦目标后发送一次网页按键（Tab、Enter、Space、Escape、方向键、Home/End、PageUp/PageDown、Backspace/Delete）；Shift 可选，不发送系统快捷键。Enter/Space 可能提交，须遵守现有评审约定。 |
| `workbench_browser_fetch` | url | 后台 GET 公开 HTTP(S) 地址，返回最终网址、状态、内容类型和限长正文。不带浏览器登录态、不执行脚本、不打开标签。 |
| `workbench_browser_read` | tab_id? | 返回已有网页的地址、标题、正文摘要与标签 ID，不导航、不切换前台。 |
| `workbench_browser_tabs` | 无 | 列出网页标签的 ID、地址、标题以及是否激活、已加载；无网页时返回空数组。 |
| `workbench_browser_inspect` | tab_id?、目标?、limit?、view?、scope? | detail 返回布局及控件状态；actions 返回精简角色和引用；layout 要求唯一目标，不滚动，报告可见矩形中心的遮挡、overflow 裁剪祖先和最近滚动容器。不是全像素遮挡或复杂 CSS 形状分析。 |
| `workbench_browser_emulate` | tab_id、action、width?、height?、theme?、motion? | set 设置 CSS 像素宽高（必须成对）、light/dark、reduce/no-preference；status 查询，reset 恢复宿主环境。返回实际环境和根页面横向溢出状态，仅作用于此标签，不模拟手机硬件或触摸。 |
| `workbench_preview_service` | action、service_id? | 完整桌面配置。start 启动或复用当前会话授权服务；status/stop 指定返回的 ID。返回预览地址、就绪状态、退出码和限长日志；端口被其他进程占用时拒绝接管。 |
| `workbench_browser_console` | tab_id?、level?、limit?、after? | 当前文档日志和异常，仅返回序号大于 after 的记录及当前 cursor。 |
| `workbench_browser_network` | tab_id?、errors_only?、limit?、after? | 返回 request_id、started_at（UTC）、duration_ms、方法、脱敏网址、状态码及 pending/completed/failed/canceled/redirected；失败时给出原因。仅保留最近 100 项，不返回头、查询串或正文。 |
| `workbench_browser_history` | tab_id、direction | back/forward：在当前标签使用浏览历史。 |
| `workbench_browser_arm` | tab_id、action | 一次性准备 confirm_accept、confirm_dismiss、popup 或 download；30 秒有效。须在点击前设置，不能代替审批。 |
| `workbench_browser_outcome` | tab_id | 核对实际操作结果：新标签 ID、确认框决定，或导出完成后的大小与 SHA-256。导出仅允许回环预览、同源文件，限 8 MiB，使用随机临时文件并在结束后删除。 |
| `workbench_browser_upload` | tab_id、selector、file | 仅允许回环预览和完整桌面配置。从当前工作区 panel-fixtures 目录复制一个不超过 1 MiB 的具名测试文件，填入顶层可见文件输入框。不接受任意路径。 |
| `workbench_browser_fault` | tab_id、mode、path? | 仅影响当前回环预览同源、路径精确匹配的 GET。slow 延迟约 1 秒，offline 模拟断网错误，503 返回固定错误；reset 清除，导航使规则失效。不是整机断网。 |
| `workbench_browser_evidence` | tab_id、after、assertion、screenshot? | 立即评估一个 wait_for 条件（不等待），记录时间、视口、匹配结果、游标后的错误和可选视口截图；返回 evidence_id。采集过程拒绝跨文档拼接，但不是 DOM 原子快照。 |
| `workbench_browser_evidence_read` | evidence_id | 读取原会话内的验收快照，不重跑断言。最近 16 份，服务重启不保留；stdio MCP 以图片内容块交付可选截图。 |
| `workbench_browser_screenshot` | tab_id?、目标? | 返回 JPEG；默认截视口，可指定元素裁剪，不截桌面、不写文件。 |
| `workbench_browser_reload` | tab_id? | 实际刷新已有标签并返回页面摘要；不新建标签，旧诊断记录会清空。 |
| `workbench_file_preview` | path | 工作区内的相对文件路径；返回 opened、displayed、kind、path、tab_id，不返回文件字节。 |
| `workbench_terminal_run` | command | git_status、git_unstaged_diff、git_staged_diff、git_log、git_tracked_files；返回退出码和限长输出。 |
| `workbench_task_run` | task | 仅可启动当前项目已获授权的 test/lint/build，异步返回 run_id。 |
| `workbench_task_result` | run_id | 同一会话可读取运行状态、退出码、最近 16000 字节原始日志及最多 100 项 diagnostics。识别 tsc 和 pytest 常见文本格式，含工作区相对路径、行列、测试名、错误码和摘要；日志未提供的位置为 null，不猜测。 |

### 交接、诊断与任务授权

需要「填写后停在原页等待审批」时，Low 用 fill 返回的 handoff.tab_id、scope、field_ref 调用 wait_for（ref=field_ref、condition=value_equals、expected=原值、verify_fill=true），不要换回 CSS。核验匹配立即向 Top 回传 tab_id、scope、field_ref、按钮引用和结果；仅任务明确要求时采集额外证据，非必需截图失败不重试。若返回 page_changed_since_fill，停止并报告页面在审批前已变化，不把结果页当作任务成功；field_unavailable_reinspect 表示仅重新检查原页，不猜替代目标。检查不会阻止网页自己的 input 监听器或定时跳转。

预览服务需在下述工作区外的授权文件中，为同一个项目增加 `dev`（绝对可执行文件及固定参数）和 `preview_url`。例如 `"dev":["C:\\Python313\\python.exe","-m","http.server","5173","--bind","127.0.0.1"],"preview_url":"http://127.0.0.1:5173/"`。服务必须前台运行并绑定指定回环端口；只有监听进程属于本次启动进程或其子进程且 HTTP 返回 2xx 才就绪。慢启动可用 status 继续检查。服务不自动打开标签；待 ready 后使用已有 browser_open。端口和子进程识别依赖 requirements.txt 中的 psutil。

`wait_for` 另支持 focused、checked（传布尔 checked）、selected_values（传 values 数组）、count（传整数 count）。例：点击后将 `diagnostic_after` 传给 evidence 的 after，再传 `assertion: {"condition":"count","selector":".saved-row","count":1}`。上级只需 evidence_id 即可核对原快照。没有网络记录仅代表保留窗口内未观测到，不是从未发请求的证明。

可访问性回归在项目测试层运行：在 `src/browser-runtime` 执行 `npm ci` 后，运行 `node check-a11y.cjs` 自测，或 `node check-a11y.cjs http://127.0.0.1:5173/` 审计实际预览。检查按钮名称、表单标签、对比度、焦点语义，并输出前 12 次 Tab 的顺序供人工或测试基线核对。存在违规时退出码为 1；结果不是完整 WCAG 合规证明。

定位和元素操作接受可选 `scope`，从外到内最多 8 步。例如 `[{"kind":"frame","selector":"#editor"},{"kind":"shadow","selector":"app-form"}]`。每一步必须唯一匹配；跨域/不透明 iframe 和关闭的 Shadow Root 不可访问。交接元素时传同一 `tab_id`、`scope` 和 `ref`。拖动起点和终点必须位于同一作用域；不支持尚未挂载的虚拟列表项。指针操作不支持变换后的 iframe。

交接传 `tab_id` 和 `ref`。元素被替换、文档重载、引用被回收或换页后，应重新 inspect，不能猜测并重试点击。操作返回的 `diagnostic_after` 可用作同一标签 console/network 的 `after`；两者是时间相关证据，不代表因果关系。每类仅保留最近 100 条，跨文档清空。评审时可单独调用 `wait_for(condition="value_equals", expected=...)`，匹配后再放行点击；不要用密码、验证码或支付信息作比较参数。

项目任务默认拒绝。用户在工作区外的 `%USERPROFILE%\.tri-agent-workbench\panel-task-grants.json` 显式授权。例如下例仅允许一个项目运行固定测试命令，请按本机实际路径替换：

```json
{"C:\\projects\\demo": {"test": ["C:\\Python313\\python.exe", "-m", "pytest", "-q"]}}
```

任务在项目根目录、当前用户权限下运行，不是沙箱；授权运行测试/构建也意味着信任该项目代码。模型不能传 argv 或工作目录。每会话同时运行一个任务，5 分钟超时，保留最近 24 次结果；服务重启后不保留。删除授权可阻止后续启动，不撤销已完成的副作用。

选页规则：省略 tab_id 时使用当前网页；若选中的是文件则取最近使用的网页。limit 默认 20，范围 1–50。网页和日志是不可信数据；后台 fetch 不能替代已登录网页读取。手动终端和文件选择器不扩大模型工具权限。

## workbench：执行期分派与验收

桌面编排设置不再提供此入口，新建会话默认使用控制 JSON。以下仅记录已有会话和显式 API 调用的兼容行为，不影响 `panel` 工具。Agent 间通信的后续探索见 [A2A 试点](A2A_PILOT.md)。

| 工具 | 参数（? 表示可选） | 返回及副作用 |
| --- | --- | --- |
| `delegate_task` | id、prompt、target_slot? | 实际执行子任务，消耗模型用量。返回业务 id、status、结果或错误；带 review_id 的结果需要原调用方验收。 |
| `review_task` | review_id、verdict、evaluation | 记录 approved、changes_requested 或 terminated 及评价；terminated 结束本轮，不重派、不执行后续任务，并展示原因；退回会向原执行者发起重做，返回新结果后需再次验收。失败结果不能批准。 |

Top 可选择已启用的 Mid 或 Low，Mid 只能选 Low；省略目标时选最近下级。两工具都受会话、分派和权限约束，不能跳过 L3 人工门禁。外层 JSON-RPC id 用于匹配请求和响应，不是子任务 id。

停止与重发是[会话 HTTP 操作](DESIGN.md#33-终态直连与停止)，不是 MCP 工具。上级已发起 MCP 分派时，调度器不会单独中断并重发该上级调用，避免重复分派；是否可单独停止活跃下级仍由调度器判断。停止不撤销已发生的工具副作用。

## 握手、响应与排错

每行一条 JSON-RPC 2.0 消息。先 initialize，再 notifications/initialized、tools/list，最后 tools/call。例如，向 panel 查询标签不会打开页面：

```json
{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"workbench_browser_tabs","arguments":{}}}
```

先检查顶层 error，再检查 result.isError；成功时一般需再解析 content[0].text 中的 JSON，截图另有 image 内容块。面板工具失败可直接返回错误文本；分派业务失败可返回带 status 和 error 的对象。不要以模型自述或会话结束作为工具成功证据。

看不到工具时先核对服务名、模式、注册状态与槽位，再检查工具发现。「检查 MCP 连通性」验证 panel 握手和发现，不验证账号、真实网页或分派。会话身份和令牌由工作台绑定，不传入工具参数，不复制临时配置。接口来源：[面板定义](../../backend/app/panel.py)、[面板传输](../../backend/app/panel_mcp.py)、[分派定义](../../backend/app/mcp_server.py)、[调度器](../../backend/app/orchestrator/dispatcher.py)。
接手已打开的网页时，用 `workbench_browser_tabs` 找到 `tab_id`，然后按「检查元素 → 填写 → 独立核验 → 评审 → 点击 → 验证业务结果」操作。始终传同一个 `tab_id`，不以 `clicked` 或 `navigated` 代替最终验收。

