# 开发者入口

要使用工作台，请看[用户说明](../README.md)。本目录存放维护资料，不参与 Web 应用启动。接手已有工作先读 [HANDOFF](docs/HANDOFF.md)；修改协作规则前先读 [DESIGN](docs/DESIGN.md)。

## 目录与分工

修改文档或项目代码前，先看[项目开发与文档维护规约](docs/CONVENTIONS.md)。

要确认当前版本和升级影响，读[版本与更新记录](docs/VERSIONS.md)；要接入新的模型客户端，按[Harness 适配指南](docs/HARNESS_ADAPTATION.md)开发和验收。

- `docs/`：[DESIGN](docs/DESIGN.md) 解释目标、架构和设计取舍；[HANDOFF](docs/HANDOFF.md) 记录已交付、验证与下一步；[MCP](docs/MCP.md) 是接口契约；[TODO](docs/TODO.md) 只列未实施的长期规划。
- `tests/backend/`、`tests/frontend/`：后端 pytest 与前端 Node 测试。两者均测试 `src/` 下的正式代码。
- `scripts/`：[verify_mcp.py](scripts/verify_mcp.py) 验证真实分派，[qoder_smoke.py](scripts/qoder_smoke.py) 验证旧原型；它们会用到真实模型，不是常规单元测试。[start-workbench.ps1](scripts/start-workbench.ps1) 只启动 `prototype/` 的 Tkinter 原型。
- `artifacts/`：本机验证产物，不是源码，不应发布。不要用真实历史会话、凭据或用户工作区验证删除行为。

## 本地开发与验证

以下命令从**源码目录 `src/`** 执行。正式桌面入口是 [start-web.ps1](../start-web.ps1)，不是开发目录中的原型启动器。Windows x64 使用 Python 3.13、WebView2 和支持直接加载 TypeScript 的 Node.js；首次构建需要 npm。Python 运行依赖见 [requirements.txt](../requirements.txt)，后端测试还需 pytest、httpx。

```powershell
.\start-web.ps1                         # 正式桌面模式
python -m pytest -q developer/tests/backend
npm.cmd --prefix frontend ci             # 仅需在缺依赖或锁文件变更时安装
npm.cmd --prefix frontend test
npm.cmd --prefix frontend run build
node developer/tests/frontend/console-layout.smoke.cjs  # 构建后运行；需本机 Edge 和 browser-runtime 的 Playwright，使用模拟数据
```

只验证 HTTP 服务可用 `.\start-web.ps1 -NoOpen`；它不能验证桌面右栏。`src/.runtime/` 混有启动缓存与历史运行产物，不要当作测试目录整批清空。修改接口要同步契约和测试；验收证据和倒序工作记录统一写入 [HANDOFF](docs/HANDOFF.md)，尚未实施的想法写入 [TODO](docs/TODO.md)。

排查停止和重发时，先用[调度器测试](tests/backend/test_dispatcher.py)验证原编排能否接续，再用 [Edge 模拟回归](tests/frontend/console-layout.smoke.cjs)检查单 Agent 直停、多 Agent 菜单和草稿保留。实际 CLI 是否能清理进程并继续对话，须另用临时会话验收。

### Windows 单文件打包

从仓库根目录在 Windows x64 上运行下列命令。构建机需要 64 位 Python（已验证 3.13）、Node.js 和 npm，以及可用的 Windows .NET Framework 编译器和 WinMetadata。脚本在 `src/.runtime/windows-package/` 创建独立 Python 环境，构建前端和原生宿主，并使用 PyInstaller 生成无控制台的单文件 EXE：

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\src\developer\scripts\build-windows.ps1
```

输出为 `release/Tri-Agent-Workbench-Windows-x64.exe`，脚本会打印 SHA-256。脚本不签名、不创建 GitHub Release，也不上传产物。桌面入口是 [`desktop.py`](../desktop.py)，不要直接运行内部 `PanelWindow.exe`。

验收时将 EXE 单独复制到源代码之外的目录，使用独立数据目录测试，避免打开真实会话：检查首页及本地 API、标题栏关闭到托盘、重复启动唤回原窗口、托盘退出后的进程状态，以及打包后两个 MCP 入口的 stdio 握手。标准桌面启动不需要 Python 或 Node.js 在 `PATH`；独立 Playwright 工具仍需 Node.js。真实模型和 CLI 需单独验收。

### 原生窗口回归（Windows 交互桌面）

在 `src/` 执行以下命令。[窗口测试](tests/backend/check-window-chrome.ps1)会短暂显示独立的测试窗口，检查边缘像素、按钮位置、八个缩放方向及最大化/还原，不需要登录模型。测试时请勿遮挡或操作测试窗口。

```powershell
$hostExe = python -c "from backend.app.panel_host import build; print(build())"
if ($LASTEXITCODE -ne 0) { throw '桌面宿主构建失败' }
powershell.exe -NoProfile -ExecutionPolicy Bypass -STA -File .\developer\tests\backend\check-window-chrome.ps1 -HostExe $hostExe -DesktopPixels -Light
powershell.exe -NoProfile -ExecutionPolicy Bypass -STA -File .\developer\tests\backend\check-window-chrome.ps1 -HostExe $hostExe -DesktopPixels
```

窗口问题先看 [WindowChrome.cs](../backend/app/WindowChrome.cs)，标签与收起按钮看 [PanelWindow.cs](../backend/app/PanelWindow.cs)。[宿主构建器](../backend/app/panel_host.py)按源码和依赖摘要选择可执行文件；更新后完全退出旧工作台再启动，不必清空缓存。
