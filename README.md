# DongxiuSkin — 英雄联盟换肤与海克斯大乱斗助手（独立绿色版）

> **⚠️ 免责声明（请务必阅读）**
> 1. **仅限技术学习与研究交流**：本项目仅用于个人对 Python/PySide6 桌面开发、OCR 图像识别、本地进程通信及前端插件架构的技术学习与研究。
> 2. **严禁商用与收费**：本项目完全免费，**严禁任何个人或组织将源码、安装包、皮肤/攻略数据用于商业用途、倒卖、付费代装、付费卡密或引流变现**。任何收费行为均与作者无关。
> 3. **风险自负**：使用本项目可能不符合游戏官方《用户协议》，由此产生的账号警告、封禁、数据异常或客户端问题均由使用者自行承担；建议学习完毕后 24 小时内删除。
> 4. **版权与侵权下架**：《英雄联盟》相关素材与数据版权归 **Riot Games** 及 **腾讯公司** 所有；社区/B站方案版权归原作者所有。如涉嫌侵权或合规问题，请联系 **`1289227619@qq.com`** 或在 [GitHub Issues](https://github.com/dongxiujiang/DongxiuSkin/issues) 提交 `[Takedown / 侵权下架]`，核实后第一时间删除下架。
>
> 完整条款请查看 [`DISCLAIMER.md`](./DISCLAIMER.md) 与 [`LICENSE`](./LICENSE)。

**DongxiuSkin** 是一款全自包含、可自由移动的英雄联盟（国服 WeGame 版 / 国际服）换肤与海克斯大乱斗（ARAM Mayhem）辅助工具。项目将原生 WAD 工具链（`bin/`）、Pengu Loader 核心与客户端插件（`pengu/`）、海克斯大乱斗符文/出装数据库与 OCR 自动识别悬浮窗、PySide6 原生桌面端以及无黑框 C# 启动器（`dongxiuskin.exe`）完整内聚在同一目录中，不依赖任何外部安装目录，复制到任意盘符或中文路径即可运行。

> **核心安全原则**：全程通过内存级 WAD 重定向（Overlay）生效，**从不修改游戏本体文件**；客户端插件通过 Windows IFEO Debugger 加载（ACE 兼容路径，无远程线程注入）；还原原版只需一键清除 IFEO 注册表项；每局游戏结束自动重置客户端插件与 LCU 队列状态，防止长时间运行卡顿。

---

## 一、总体系统架构

项目采用 **五层解耦架构**，严格对齐开源 **Rose (`Alban1911/Rose`)** 客户端协议与 **CSLOL / LTK** 资源覆盖管线：

```text
┌──────────────────────────────────────────────────────────────────────────────┐
│ 1. 启动与表现层 (Presentation & Launcher)                                     │
│    dongxiuskin.exe (C# WinForms 无黑框提权壳)                                 │
│      └─► main.py ─► bootstrap.py (首次图形化依赖安装)                         │
│            └─► PySide6 原生界面 (native_window / theme / widgets)            │
│                └─► [兼容回退] Tkinter 启动器 (gui/launcher.py) / CLI 菜单    │
└───────────────────────────────────┬──────────────────────────────────────────┘
                                    │ 静默子进程 (CREATE_NO_WINDOW) + 日志管道
┌───────────────────────────────────▼──────────────────────────────────────────┐
│ 2. 换肤编排与本地 Bridge 层 (Orchestration & Local Bridge)                    │
│    tools/dongxiuskin_server.py (常驻主服务 · Rose 标准协议)                   │
│      ├─► dongxiuskin/core/bridge.py   (HTTP + 纯标准库 WebSocket :50000)      │
│      ├─► Latest-Wins 异步构建线程      (防阻塞、最后 2.5s 抢跑与合并)         │
│      └─► dongxiuskin/core/app.py      (配置 / 皮肤库 / 状态机 / 授权 / 日志)  │
└──────────────┬───────────────────────────────────────────┬───────────────────┘
               │ WS (ws://127.0.0.1:50000)                 │ HTTPS (127.0.0.1)
               │ phase-change / skin-state /               │ PEB 读命令行凭据
               │ skip-base-skin / event / chroma-selection │
┌──────────────▼─────────────────────────┐  ┌──────────────▼───────────────────┐
│ 3. 客户端插件层 (LeagueClientUx CEF)    │  │ 4. LCU 通信层 (lcupeb / lcu)     │
│    pengu/core.dll (IFEO #6000 载入)     │  │    NtQueryInformationProcess     │
│      ├─► ROSE-UI          (解锁+防弹回) │  │    读取 --app-port / auth-token  │
│      ├─► ROSE-SkinMonitor (轮播皮肤监控)│  │    ├─► /gameflow-phase         │
│      ├─► ROSE-ChromaWheel (炫彩轮盘)    │  │    ├─► /champ-select/v1/session │
│      ├─► sona             (自动接受/    │  │    ├─► /skin-carousel-skins    │
│      │                     大乱斗无CD)  │  │    └─► PATCH my-selection      │
│      └─► DongxiuSkinUnlock (就绪心跳)   │  └─────────────────────────────────┘
└────────────────────────────────────────┘
               │
┌──────────────▼───────────────────────────────────────────────────────────────┐
│ 5. WAD 构建与局内注入层 (Overlay Pipeline · bin/ + skins/)                    │
│    skins/**/*.fantome ─► 解包 ─► bin/ltk_compat.exe normalize (补全 WAD)      │
│      ─► bin/mod-tools.exe mkoverlay (合并游戏基底生成完整 Champion WAD)       │
│      ─► bin/ltk_compat.exe stamp ─► 原子替换 data/overlay-engine/overlay/     │
│      ─► bin/mod-tools.exe runoverlay (cslol-dll.dll Hook CreateFileA 重定向)  │
└──────────────────────────────────────────────────────────────────────────────┘
```

---

## 二、核心工作流程（Rose 标准协议 + 大乱斗适配）

### 2.1 客户端插件加载（ACE 兼容路径）
1. 用户点击 **「① 首次开启换肤插件」**（或菜单 `[2]`）：
   - `dongxiuskin/core/pengu.py` 同步内置插件并写入 `config.ini`（`disabled=0`、`loaderpath=<当前目录>\pengu`）。
   - `dongxiuskin/core/ifeo.py` 写入 64 位注册表视图：
     ```text
     HKLM\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Image File Execution Options\LeagueClientUx.exe
     Debugger = rundll32 "<当前目录>\pengu\core.dll", #6000
     ```
2. 重启游戏客户端后，Windows 在创建 `LeagueClientUx.exe` 早期通过 `core.dll` 导出函数 `#6000` 载入 Pengu Loader 并加载 `pengu\plugins\` 中的插件（仅挂 UX 进程，不挂 `LeagueClient.exe`，不产生远程线程）。

### 2.2 选人 / 大乱斗阶段与换肤触发时序
1. **实时阶段同步（`phase-change`）**：
   - 服务端持续同步 LCU `/lol-gameflow/v1/gameflow-phase` 并广播 `{type: "phase-change", phase}`：
     - 进入 `InProgress`（进对局）：`ROSE-UI` 与 `ROSE-SkinMonitor` 自动暂停 DOM 监听和 250ms 轮询，局内零额外性能消耗；
     - 回到 `Lobby`：自动重置状态、清空旧 Overlay。
2. **自由浏览与大乱斗换英雄（零卡顿、零弹回）**：
   - `ROSE-UI` 负责解锁皮肤卡片样式与点击交互；`ROSE-SkinMonitor` 读取轮播中央当前皮肤名，通过 WS 发送 `{skin: "<皮肤名>"}`（以及 `ROSE-ChromaWheel` 发送 `chroma-selection`）。
   - 服务端用当前英雄的 `lcu_skin_map`（去空格/标点归一化 + 禁止原皮子串误命中）解析出 `skinId`，仅更新内存中的 `desired` 并回推 `skin-state`，**浏览期间完全不写 LCU、不重建 WAD**。
   - **大乱斗共享池换英雄**：轮询检测到 `champ_id` 变化（并原生识别 `session.benchEnabled`），立即清空旧英雄意愿与残留 WAD、强制重拉新英雄皮肤名表与 `owned` 集合，并触发 `ROSE-SkinMonitor` 重置 `lastLoggedSkin` 重新上报新英雄皮肤。
3. **倒计时阈值触发（`injection_threshold`）与防弹回时序**：
   - 当倒计时进入 `FINALIZATION` 且剩余 `<= 2.5s`、进入 `GAME_STARTING` 或退出选人进入加载瞬间：
     - **原皮或账号已拥有皮肤**：直接跳过注入并清理旧 Overlay，交由官方客户端原生加载；
     - **未拥有皮肤**：由后台 **Latest-Wins 异步线程** 严格按以下顺序执行：
       1. 先向 `ROSE-UI` 广播 **`skip-base-skin`**（武装 5 秒一次性拦截器）；
       2. 等待 `80ms` 后再检查 LCU 槽位并执行 **`force_base_skin`**（将 LCU 设为必拥有的基础槽位 `champ * 1000`，LCU 推回的原皮回显被 `ROSE-UI` 静默吞掉，轮播不弹回）；
       3. 解包 `.fantome` → `ltk_compat normalize` → `mod-tools mkoverlay` → **纯 Python WAD v3 音频重映射（补齐国服 `.zh_CN.wad.client` 中文语音与 `.wad.client` 技能音效）** → `ltk_compat stamp` → 原子替换 `overlay/` → 启动 `mod-tools runoverlay`（选人期仅等 1.0s 确认进程拉起，整体约 1.5~2s）。
   - 若最后 2.5 秒内仍在切皮肤，后台 Latest-Wins 线程会自动跳过中间划过的皮肤，仅追最后停住的那一款，在游戏进程拉起读取 WAD 前（4~10s 缓冲期）完成挂载。

---

## 三、完整目录与模块清单

```text
DongxiuSkin/
├── dongxiuskin.exe                 # C# 编译的原生无黑框提权启动器（推荐直接双击）
├── main.py                         # Python 主入口（PySide6 原生界面 / --cli / --tk / --gen-card）
├── config.json                     # 主配置（全相对路径，仅 game_dir 指向游戏安装目录）
├── version.json                    # 版本元数据
├── DongxiuSkin.bat                 # 管理员命令行控制台菜单（备用入口）
├── run.bat                         # 自动编译（若缺失 exe）并启动 dongxiuskin.exe
├── build_exe.bat                   # 使用系统 .NET csc.exe 重新编译 dongxiuskin.exe
├── 一键激活-ACE安全.bat             # 独立执行 IFEO 激活
├── 一键玩.bat                       # 固定默认皮肤常驻守护入口
├── 一键诊断.bat                     # 生成诊断报告到桌面 DongxiuSkinDiag.txt
├── 体验皮肤.bat                     # 命令行临时试用指定皮肤 ID
├── 重启客户端.bat                   # 关闭客户端并按当前目录重写 loader config.ini
├── README.md                       # 本文档（项目架构与使用指南）
├── README_NativeUI.md              # 新手 3 步快速说明
│
├── launcher/
│   └── dongxiuskin_launcher.cs     # C# 启动器源码（自动 UAC 提权 + 多路径定位 pythonw.exe）
│
├── bin/                            # 内置原生构建与注入工具链（~5.4 MB）
│   ├── mod-tools.exe               # CSLOL mkoverlay 构建 + runoverlay 注入宿主
│   ├── cslol-dll.dll / .stub       # 注入游戏进程的 CreateFileA Hook DLL
│   ├── ltk_compat.exe              # WAD normalize（空壳补全）与 stamp 标记工具
│   ├── ltk-manager.exe             # 备用 LTK 管理器
│   ├── ltk_patcher_host.exe / .dll # 备用 LTK 注入宿主与补丁 DLL
│   ├── vcruntime140.dll            # VC++ 运行库
│   └── riotgames.pem               # Riot 根证书副本
│
├── pengu/                          # 内置 Pengu Loader 与客户端插件（~2.1 MB）
│   ├── core.dll                    # 官方免费版 Pengu core.dll (455,864 B, ordinal #6000)
│   ├── config.ini / datastore      # 运行时生成的加载器配置与插件存储
│   └── plugins/
│       ├── ROSE-UI/                # 皮肤解锁 CSS + skip-base-skin 拦截器
│       ├── ROSE-SkinMonitor/       # 选人轮播皮肤监控 + WS Bridge 客户端
│       ├── ROSE-ChromaWheel/       # 炫彩皮肤选择轮盘
│       ├── ROSE-CustomSkinSelector/# 自定义皮肤选择扩展
│       ├── sona/                   # 辅助插件（自动接受对局 + 大乱斗无 CD 换英雄）
│       └── DongxiuSkinUnlock/      # 轻量桥接就绪心跳插件
│
├── skins/                          # 内置皮肤资源库（~580 MB，11,051 款 .fantome）
│   ├── skins/                      # 标准版本皮肤包
│   └── classic/                    # 经典/历史皮肤包
│
├── dongxiuskin/                    # 核心 Python 包
│   ├── __init__.py                 # 自动安装 Windows 全局无黑框子进程补丁
│   ├── core/
│   │   ├── app.py                  # 应用编排引擎（组装配置/皮肤库/LCU/Overlay/Bridge）
│   │   ├── config.py               # 相对路径配置解析（所有资源基于项目根目录）
│   │   ├── library.py              # 相对路径皮肤索引读写与动态绝对路径解析
│   │   ├── skinpack.py             # .fantome ZIP 容器元数据解析与 WAD 提取
│   │   ├── bridge.py               # 纯标准库 HTTP + WebSocket (RFC 6455) 本地桥接服务
│   │   ├── lcupeb.py               # 纯 ctypes 读 LeagueClientUx.exe PEB 命令行凭据
│   │   ├── lcu.py                  # LCU HTTPS 客户端（本地环回免严格证书校验 + force_base_skin）
│   │   ├── lcudiscover.py          # LCU 本地端口探测兜底
│   │   ├── audio.py                # 纯标准库 WAD v3 语音（.zh_CN.wad.client）与技能音效重映射引擎
│   │   ├── overlay.py              # normalize -> mkoverlay -> audio patch -> stamp -> 原子替换 -> runoverlay
│   │   ├── pengu.py                # Pengu 配置写入、插件同步与 d3d9 备份/还原
│   │   ├── ifeo.py                 # HKLM 64 位视图 IFEO Debugger 安装/查询/清除
│   │   ├── injector.py             # LoadLibraryW 进程注入工具（兼容中文路径）
│   │   ├── activator.py            # ACE 安全激活编排
│   │   ├── sona_switch.py          # 读写内置 sona/index.js 开关默认值
│   │   ├── unlock.py               # ownership 扫描与 skip-base-skin 广播
│   │   ├── mounter.py              # 四阶段挂载状态机
│   │   ├── noconsole.py            # 全局 subprocess.Popen CREATE_NO_WINDOW 补丁
│   │   ├── auth.py / machine.py    # 离线卡密 / JWT / DPAPI 票据子系统
│   │   ├── logger.py               # 结构化运行日志写入与尾部读取
│   │   └── updater.py              # 版本检查与本地备份更新
│   ├── gui/
│   │   ├── native_window.py        # PySide6 原生主窗口（3 步引导/虚拟万级皮肤表/实时日志/体检/清理）
│   │   ├── theme.py                # 亮白/深色护眼 QSS 主题 + Windows DWM 标题栏适配
│   │   ├── widgets.py              # 高性能 SkinTableModel / ToggleSwitch / StatusDot / Toast
│   │   ├── bootstrap.py            # 首次启动白色进度窗（缺失 PySide6 时静默自动安装）
│   │   └── launcher.py             # Tkinter 轻量回退界面（main.py --tk）
│   └── plugins/
│       └── DongxiuSkinUnlock/      # 插件源码（激活时自动同步到 pengu/plugins/）
│
├── tools/                          # 命令行与常驻服务端脚本
│   ├── dongxiuskin_server.py       # 换肤核心常驻服务（Rose 协议 + 大乱斗适配 + Latest-Wins）
│   ├── dongxiuskin_server_admin.py # 自动 UAC 提权启动服务端
│   ├── dongxiuskinctl.py           # 控制台命令实现（status/activate/restore/start/skin/list/diagnose）
│   ├── activate_ace_safe.py        # 命令行 ACE 安全 IFEO 激活与还原
│   ├── dongxiuskin_guard.py        # 固定默认皮肤常驻守护
│   ├── try_skin.py                 # 命令行单皮肤试用
│   ├── dongxiuskin_diag.py         # 诊断报告生成器
│   └── dongxiuskin_clean.py        # 白名单安全缓存清理与核心文件完整性校验
│
├── data/
│   ├── dongxiuskin-library.json    # 11,051 款皮肤相对路径索引（核心文件，勿删）
│   ├── overlay-engine/             # [运行时缓存] mods/overlay/injector.log（可安全清理）
│   └── dongxiuskin-*.log           # [运行时日志] 运行与 UI 日志（可安全清理）
│
├── backup/                         # 历史重构前的核心文件备份
└── tests/
    └── test_core.py                # 11 项核心引擎单元测试
```

---

## 四、本地 Bridge 通信协议（`127.0.0.1:50000`）

| 通道 | 端点 / 消息类型 | 方向 | 说明 |
|---|---|---|---|
| HTTP | `GET /bridge-port`、`/port` | 插件 → 后端 | 返回纯文本端口号（供 `ROSE-SkinMonitor` 50000–50010 自动发现） |
| HTTP | `GET /bridge/state`、`/bridge/recent` | 内部 → 后端 | 查询挂载快照与近期事件 |
| HTTP | `POST /bridge/publish` | 插件 → 后端 | 上报 `sona-ready`、`dongxiuskin-plugin-ready` 等事件 |
| WS | `event` / `skin-sync` (`{skin}`) | `ROSE-SkinMonitor` → 后端 | 上报选人轮播中央当前显示的皮肤名 |
| WS | `chroma-selection` | `ROSE-ChromaWheel` → 后端 | 上报选中的炫彩 ID 与基础皮肤 ID |
| WS | `phase-change` (`{phase}`) | 后端 → `ROSE-UI` / `SkinMonitor` | 同步 `Lobby` / `ChampSelect` / `InProgress` 阶段，控制监听启停与状态重置 |
| WS | `skin-state` | 后端 → `ROSE-SkinMonitor` | 回推解析后的 `{skinId, championId, skinName, hasChromas}` 同步前端状态 |
| WS | `skip-base-skin` | 后端 → `ROSE-UI` | 在 `force_base_skin` 前 80ms 发送，令 `ROSE-UI` 静默拦截随后的原皮回显 |

---

## 五、全自包含与可移植设计要点

1. **零绝对路径依赖**：`config.json` 中 `skin_library="skins"`、`tools_dir="bin"`、`loader_dir="pengu"` 均相对项目根解析；`data/dongxiuskin-library.json` 全部存储相对路径，加载时动态拼接当前目录。
2. **目录移动自动感知**：原生界面的首页与体检页会比对注册表 IFEO 值与当前目录 `pengu\core.dll` 是否一致；若文件夹被移动到新路径，会自动提示重新点一次「① 首次开启换肤插件」刷新注册表路径。
3. **中文路径全面兼容**：调用 `mod-tools.exe` / `ltk_compat.exe` 统一通过 Win32 `GetShortPathNameW` 转为 8.3 短路径；DLL 注入改用 `LoadLibraryW` 宽字符。
4. **Python 3.13 LCU SSL 兼容**：本机环回 `127.0.0.1` 的 LCU HTTPS 连接使用无严格链校验的 `SSLContext`，避免 OpenSSL 3.x 因 Riot 旧版自签名证书缺少 `Authority Key Identifier` 而拒连。
5. **全程无黑框**：C# 启动器以 `winexe` 方式通过 `pythonw.exe` 启动，Python 侧在 `dongxiuskin/__init__.py` 全局注入 `CREATE_NO_WINDOW` 补丁，禁止 `tasklist`、`mod-tools`、`ltk_compat`、`pip` 弹出闪动控制台。

---

## 六、日常使用、还原与维护

### 6.1 日常使用（推荐原生界面）
1. 双击 **`dongxiuskin.exe`** 启动（自动请求管理员权限、无黑框）。
2. **首次使用或移动本文件夹后**：点 **「① 首次开启换肤插件」** → 彻底退出并重新打开一次英雄联盟客户端。
3. 点击右上角 **「▶ 开始换肤（保持开启）」**，正常进游戏选人（大乱斗可随意换英雄、翻皮肤），倒计时结束自动挂载目标皮肤进入对局。

### 6.2 停止换肤 / 还原纯净原版
1. 点击 **「■ 停止换肤」**；
2. 点击 **「恢复纯净原版游戏」**（清除 IFEO 注册表并还原备份 DLL），重启客户端即完全恢复官方原版。

### 6.3 命令行维护与自检
```powershell
# 运行 11 项核心单元测试
python -m unittest discover -s tests -v

# 校验 29 项受保护核心文件完整性
python tools\dongxiuskin_clean.py --verify

# 预览 / 清理运行时缓存（overlay WAD、日志、__pycache__，绝不碰源码与皮肤库）
python tools\dongxiuskin_clean.py
python tools\dongxiuskin_clean.py --apply

# 无界面打印当前状态
python main.py --cli
```
