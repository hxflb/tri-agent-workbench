# 新 Harness 适配指南

**先判断是否需要新适配器。** Harness 是负责启动或连接模型、传递输入、解析原生事件及终止执行的客户端，不是模型名或协作槽位。如果只是同一 CLI 新增模型，先检查模型目录与配置映射，不要新增一套执行器。新增 Harness 的最小目标是：能被发现、能在临时会话中完成一轮、能可靠报告失败和停止；支持续接、面板或分派均需另外举证。

## 1. 固定一个可复现的原生样例

记录客户端版本、发现方式、无交互启动方式、本机登录来源、工作目录和原生输出格式。用临时工作区实际观察成功回答、未登录和中途停止。保留脱敏的输入/事件样例作回放，不提交访问令牌、认证目录或真实聊天记录。把模型列表、推理强度、附件、权限、续接、用量、MCP 分别标为“已验证 / 不支持 / 待验证”；不要从另一家 CLI 推断。

## 2. 实现后端契约

在 `backend/app/adapters/` 下新增模块，实现 [AgentAdapter](../../backend/app/adapters/base.py)。按原生协议选参照：[Qoder](../../backend/app/adapters/qoder.py) 适合逐行 JSON 子进程，[Codex](../../backend/app/adapters/codex_cli.py) 适合有会话和回合 ID 的客户端，[DSH](../../backend/app/adapters/dsh_cli.py) 展示 profile 与配置补丁接入。

1. **能力与发现**：给 `ProviderMetadata` 指定稳定且唯一的 `provider_id`，显式覆盖实际的认证方式、推理档位、权限模式和能力标志，不盲用默认值。`check_health` 分辨客户端缺失或不可运行；`check_auth` 分辨未登录。分别返回 `Status`，不可用不应拖垮其他槽位。`list_models` 依据真实目录或有依据的静态清单，未知档位不伪造。
2. **执行与事件**：实现异步生成器 `stream_turn`，接收 `prompt`、`context`、`attachments`、`model_config`、`permission_mode`、`session_ref` 和 `profile`。按原生语义生成 `StreamEvent`：过程与工具事件分开，每轮只交付一次权威最终 `message`；异常退出、解析错误或没有最终结果不能当作成功。原生用量缺失保持未知，不估算 token。
3. **权限与附件**：只映射原生支持的权限；不能交互批准时明确报告限制，不能静默提升权限。附件按[附件处理入口](../../backend/app/attachments.py)的引用约定处理；不能读取文件就不要声明支持，不能因为收到路径就上传文件正文。
4. **中止与恢复**：实现可重复安全调用的 `abort()`，终止本轮进程及其仍运行的子任务，释放资源。流被取消或关闭后也要清理资源，使同一适配器实例能够再次调用。原生支持续接时发出 `native_session_id` 事件，并在下一轮实际使用 `session_ref`；否则不声明 `supports_resume`。调度器的「重发当前调用」由用户显式触发，会重新发送本次提示词，不等同于恢复原生进程，也不回滚工具写入。

## 3. 接进运行时、账户和界面

- **必做：运行时工厂。** 将稳定的 `harness_id` 映射到 [RuntimeManager](../../backend/app/runtime.py) 的适配器工厂，核对 `_validate` 对路由、账户、推理和权限的限制。工厂应返回独立实例，避免并行 Worker 共用进程句柄。只在 [ProviderRegistry](../../backend/app/adapters/registry.py) 注册，并不会让桌面设置自动出现新账户。
- **桌面可选账户：打通完整路径。** 扩展[本机账户名单与偏好](../../backend/app/local_accounts.py)，对照[服务入口](../../backend/app/main.py)、[会话配置](../../backend/app/sessions.py)和[运行时组合测试](../tests/backend/test_runtime_composition.py)检查登录探测、模型列表、槽位保存及历史快照恢复。在[前端设置](../../frontend/src/settings.ts)和[模型身份展示](../../frontend/src/modelIdentity.ts)核对选项、默认值与显示名。验收标准不是“出现菜单”，而是选中后能发送，并能在刷新后恢复相同绑定。
- **可选：面板、分派与维护。** 支持原生 MCP 时按 [MCP 契约](MCP.md) 验证注册、工具发现、调用、失败与退出清理。接入 `panel` 不代表可以启用 `workbench` 分派；后者还须证明结果回到实际调用方、审批和返工有效。托管安装/卸载、原生任务列表和原生会话删除也不是基础能力；仅在对应接口可安全验证时接入[维护入口](../../backend/app/maintenance.py)和原生任务功能，未支持的操作不得在 UI 中承诺。

## 4. 何时可标为“已适配”

- **回放测试**：在 `developer/tests/backend/` 加入新客户端的脱敏样例，覆盖正常结束、分段与最终正文去重、错误退出、中止，以及缺失用量。支持续接时测试第二轮收到原生 ID；支持工具时验证调用和结果的配对。
- **组合回归**：从项目根目录执行以下命令，再运行新增适配器自己的测试文件。涉及界面时追加 `npm.cmd --prefix frontend test` 和 `npm.cmd --prefix frontend run build`。

  ```powershell
  python -m pytest -q developer/tests/backend/test_adapter_contract.py developer/tests/backend/test_runtime_composition.py developer/tests/backend/test_local_logins.py
  ```

- **真实验收**：用临时会话选中新账户与模型，完成一次直接回答，并中止一轮正在执行的任务。逐项实测声明过的可选能力；例如“支持续接”要让第二轮正确引用第一轮的内容，“支持共享网页”要由另一 Harness 不重新导航地读回同一标签。模拟输出通过、工具握手成功或页面 HTTP 200 都不能替代这一步。
- **停止后重发**：中断一条正在输出的调用，确认原进程退出，点击「重发当前调用」后能收到新结果、不会继续混入旧输出。若还声明原生续接，核对中断前可用的 `session_ref` 在重发时是否仍然有效；不要用正常结束后的续问代替这项验收。
- **交付记录**：在 [HANDOFF](HANDOFF.md) 写明 Harness 版本、平台、哪些是回放验证、哪些是真实回合及剩余限制；用户入口变化更新根 README，产品版本变化更新 [VERSIONS](VERSIONS.md)。没有账号或没有完成实测时，明确标为“已实现、待实测”，而不是“已验收”。
