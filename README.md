# UpdateHub

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.8%2B-blue.svg)](https://www.python.org/)
[![Platform](https://img.shields.io/badge/Platform-Windows-lightgrey.svg)](#)

本地 GitHub 软件更新管理器。零第三方依赖（仅 Windows 系统 API + Python 标准库），双击即用的窗口程序。

把散落在各个盘里的 GitHub 开源软件（便携版、绿色版、源码构建版）收进一个清单：读本地 exe 的真实版本、比对 GitHub 最新 Release、一键下载安装。

当前版本：v0.6.1

## 功能

| 功能 | 说明 |
|---|---|
| 任务可管理 | 下载任务支持**暂停/继续**（内置下载）、**删除记录**、**重新安装**（安装包还在就直接再装，删了就自动重新下载）、**一键清空已完成** |
| 并发不丢安装 | 多任务同时下载时，安装阶段串行执行、任务表读改写加锁，修掉"后面的任务装完但状态/卡片不更新"的问题 |
| 角标只算下载中 | 下载中心标签上的数字只统计正在下载的任务，暂停/完成/失败都不计入 |
| 下载方式可选 | 设置里选「内置下载」（默认，程序自己流式下载，**不依赖 IDM**）或「Internet Download Manager」；选 IDM 但本机没装会自动回落内置 |
| 下载/安装进度 | 内置下载实时显示百分比、已下大小、速度；自动安装时显示「解压 12/61 个文件」「安装程序运行中」等阶段 |
| 安装包清理 | 可选安装成功后**立即删除**下载包或**保留**；只删成功的，失败保留方便重试 |
| 多尺寸图标 | exe 图标改为 16~256 共 9 档（小尺寸用 BMP 条目），修掉只塞一张 64×64 PNG 时资源管理器显示空白图标的问题 |
| 检查即刷新版本 | 「一键检查更新」先读磁盘上 exe 的真实版本再比 GitHub，手动升级过的软件不再误报"有更新"；原来的「刷新版本」按钮已并入该按钮 |
| 下载/安装分离 | 设置里两个目录：`下载位置`（下载器存盘）、`安装位置`（zip 解压落地），各带「打开目录」按钮 |
| 资产按平台过滤 | 详情页默认只显示与本机匹配的 Windows 资产，点「展开全部」才看全量（其他平台置灰划掉） |
| 图标优先 README | 取图标时先抓仓库 README 里的方形 logo，没有才退回 exe 提取；详情页可手动「从仓库取图标」 |
| 自动安装 | 下载完成后按配置静默安装：zip/7z 解压到安装位置（单层目录自动去掉），并把 exe、版本、图标重新索引 |
| 窗口化 | 双击 `UpdateHub.exe` 直接弹出独立窗口（pywebview + WebView2），不是浏览器标签页；缺 WebView2 时自动退回 Edge 应用模式窗口 |
| 一键启动 | 双击卡片启动软件，自动在最多 3 层子目录里找主程序，跳过 unins/setup/update 类 exe |
| 便携包优先 | 下载时优先选 zip（打开即用），没有 zip 才回退 exe/msi；setup/installer 类安装器自动降权 |
| 双视图 | 卡片视图（六列，一屏 12 个）/ 列表视图（一行一个），选择记忆到本地 |
| Token 说明 | 设置里的 GitHub Token 带完整获取步骤，5 分钟把额度从 60 次/小时提到 5000 次/小时 |

## 目录结构

```
UpdateHub/
├── server.py             # 主程序：内嵌 HTTP 服务 + GitHub API + 下载/安装引擎
├── window.py             # 窗口入口：pywebview → Edge 应用模式 → 浏览器 三级兜底
├── build.py              # PyInstaller 打包脚本（onedir）
├── make_icon.py          # 生成多尺寸 icon.ico
├── web/                  # 界面（纯 HTML/CSS/JS，无框架）
│   ├── index.html
│   ├── app.js
│   └── style.css
├── data/                 # 运行期数据（清单/配置/图标/日志），不入库
├── dev_run.bat           # 开发态启动（窗口模式）
├── start_updatehub.bat   # 开发态启动（浏览器模式）
└── requirements.txt      # 可选依赖说明
```

## 启动方式

**源码（开发态）**

```bash
python server.py          # 只要服务，自动开浏览器
python window.py          # 窗口模式（需 pip install pywebview）
UPDATEHUB_UI=edge python window.py   # 强制 Edge 应用模式窗口
```

首次运行会在程序目录下自动创建 `data/`，并写入默认 `config.json` / `apps.json`。

**exe（打包后）**

双击 `dist\UpdateHub\UpdateHub.exe`，弹出程序窗口。关闭窗口即退出。
诊断日志：`data\window.log`（窗口启动）、`data\launch.log`（启动软件）。

## 打包

```bash
pip install pyinstaller pywebview
python build.py
```

产物 `dist\UpdateHub\`（onedir，约 25 MB，含 pywebview + WebView2 运行库）。

```
dist/UpdateHub/
├── UpdateHub.exe      # 启动器（窗口子系统，无控制台）
├── _internal/         # Python 运行时 + pywebview + pythonnet
├── web/               # 界面文件，可自行改样式
├── data/              # 清单/配置/图标/日志，可备份迁移
└── 使用说明.txt
```

## 界面结构

- **已安装软件**：卡片/列表两种视图，支持分组、搜索、导入导出；双击卡片启动
- **检查更新**：只列有更新的软件，一键下载
- **下载中心**：粘贴 GitHub 地址 → 解析最新 Release → 选资产 → 下载（内置或 IDM），任务可暂停/继续/重装/清理

## 数据文件

全部位于 `data/`，已被 `.gitignore` 排除（含本机路径，不适合入库）。

| 文件 | 内容 |
|---|---|
| `data/apps.json` | 软件清单（含本地版本、exe 路径、分组、忽略版本） |
| `data/config.json` | 代理、Token、每日检查时间、下载目录、安装目录、下载方式、自动安装与安装包清理策略 |
| `data/groups.json` | 自定义分组 |
| `data/tasks.json` | 下载任务记录 |
| `data/icons/*` | 软件图标：README logo（png/jpg/svg 原图）或 exe 提取的 64×64 PNG |
| `data/window.log` / `data/launch.log` | 诊断日志 |

## 实现要点

- **版本比较**：正则提取 `x.y.z[.w]` 转元组比较，忽略 `v` 前缀与后缀
- **本地版本**：ctypes 调 `GetFileVersionInfoW` / `VerQueryValueW` 读 exe 的 FileVersion，遍历 Translation 兜底
- **限流保护**：检查前先查 `rate_limit`，额度为 0 时立刻返回精确恢复时间，不做无意义的连续失败请求
- **代理**：显式设置 ProxyHandler（环境变量里的端口不可靠），MITM 代理下关闭证书校验
- **下载引擎**：内置下载用 `urllib` + 64KB 分块，进度每 0.5 秒写进 `tasks.json`；IDM 模式用注册表 `StartDlgShowing` 关掉开始弹窗后命令行投递，再轮询文件大小判断完成
- **子进程环境**：给启动/打开目录的子进程清理 PATH 里的 `_internal` 与 `_PYI*` 变量，避免子进程加载到打包的 DLL 而"启动即死"
- **进程校验**：启动后用 Toolhelp 快照按进程名确认真的起来了，没起来就退回 ShellExecute（等价双击）
- **版本判定**：`decide_status()` 统一算状态，避免"本地版本变了但 status 还是旧的 outdated"
- **exe 定位**：写 `exe_path` 只认 `find_launch_exe` 的 GUI 主程序，绝不写 `find_main_exe`（可能选中 `xxx-cli.exe`）
- **README 图标**：README 的 html 媒体类型不改写相对路径，需自行拼到 `raw.githubusercontent.com/<repo>/HEAD/`；按关键词排掉徽章/截图，再用长宽比与边长只收"像 logo"的图

## 已知限制

- 图标与启动依赖本机 exe 存在；路径被移动后需在详情页手动「从仓库取图标」或重新检查更新
- 每日自动检查只在程序运行期间生效（窗口关掉就停了）
- 窗口版依赖 Edge WebView2 运行时（Win10/11 一般自带）
- 内置下载不支持断点续传（中断后整包重下）；IDM 模式拿不到实时百分比，只能按文件大小变化估算进度
- 自动安装对 `.exe/.msi` 只能靠安装器自己的静默参数（`/VERYSILENT /S`、`msiexec /qn`），个别安装器不认就装不上，日志见 `data/tasks.json` 的 `install_log`
- 在受限沙箱/服务会话里跑本程序时，启动子进程会被系统拒绝（exit 5）；正常双击运行不受影响

## 许可证

[MIT](LICENSE)
