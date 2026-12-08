# Tri-Agent Workbench

Windows x64 多 Agent 工作台。从 [GitHub Releases](https://github.com/hxflb/tri-agent-workbench/releases) 下载 `Tri-Agent-Workbench-Windows-x64.exe` 后双击运行。更新时先从系统托盘选择「退出」，再换用新 EXE。程序需要 Microsoft Edge WebView2 运行时；发行文件未签名，Windows 可能显示安全提示。

从源码运行时，在仓库根目录双击 [`start-workbench.bat`](start-workbench.bat)。本地构建产物放在 `release/`，不随源码提交。

- [使用说明](src/README.md)：会话、运行模式、角色提示词和工具设置。
- [版本与更新记录](src/developer/docs/VERSIONS.md)：发行内容、升级方法和验证范围。
- [开发与打包](src/developer/README.md#windows-单文件打包)：从源码构建 EXE 并验证桌面行为。
- [开发交接](src/developer/docs/HANDOFF.md)：实现范围与验证边界。
- [A2A 本机试点](src/developer/docs/A2A_PILOT.md)及[后续规划](src/developer/docs/TODO.md)。
