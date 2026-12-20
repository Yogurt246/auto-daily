# 游戏日常编排器（auto_daily）—— 全自动版

一句话：**双击桌面上的「一键日常」**（或到点由计划任务自己拉起），程序会依次把三个
游戏的日常脚本跑完，**中间不需要点任何按钮**；全部结束后按你的设置弹提示 / 倒计时关机。

> 想改「几点跑」「跑完关不关机」「今天想跑哪几个游戏」：打开界面点 **⚙ 设置**（见下面第三节）。
> 只想立刻跑一次：双击 **一键日常** —— 它不给界面，直接开跑（**手动跑绝不关机**）。
> 新机器 / 入口坏了：先双击一次 **`install_shortcuts.bat`** 装好入口（见 三.0）。

固定顺序：**绝区零 ZZZ（OneDragon 一条龙）→ 终末地 Endfield（MaaEnd / MXU）→ 异环 NTE（ok-nte）**
（异环放最后，因为它关掉之后过一会儿会自己弹出启动器，放中间会干扰后面的阶段。）

```
F:\Deepseek Garbage\02_auto_daily\orchestrator\
├─ 一键日常（管理员）.lnk    ★ 平时就用这个：双击 → 直接跑（无界面，管理员权限）
├─ 启动游戏日常编排器.lnk    ★ 要改设置 / 盯着看时用这个：双击 → 打开界面
├─ install_shortcuts.bat     ★ 首次一次性安装：建计划任务 + 重建快捷方式（双击即可，会自己请求管理员）
├─ install_shortcuts.py      上面那个 .bat 真正执行的脚本（右键「以管理员身份运行」也行）
├─ 以管理员运行.pyw          启动器（自己找带 tkinter 的 Python + 自己提权）；新入口不再依赖它，留作备用
├─ auto_daily.py            主程序（tkinter 界面 + 编排线程，只用标准库）
├─ config.json              三个阶段、完成标记、超时、关机行为（可随时改，改完不用重启）
├─ config.json.bak          上次在界面里点「保存」时自动留的备份
├─ auto_daily.log           运行日志（无人值守时事后查账用）
├─ auto_daily.lock          单实例锁（运行中才有；程序被强杀后可手动删）
├─ setup_schedule.ps1       注册/删除「定时运行」的计划任务（界面里的「保存」会自动调它）
├─ run_auto_daily.bat       备用命令行入口（本机 .bat 无文件关联，双击打不开，给计划任务用）
├─ find_python.ps1          找一个带 tkinter 的 Python 并记到 python_path.txt
├─ list_windows.py          自检小工具：列出所有窗口的标题+类名（核对 require_window 用）
├─ selftest.py              端到端自测（假阶段验证「日志标记→推进→超时→收尾」）
└─ README.md
```

> 桌面上的 **「一键日常」/「一键日常（管理员）」** 和 **「游戏日常编排器」/「游戏日常编排器（管理员）」**
> 跟本目录的 `.lnk` 是同一份（双击桌面那个就行）。装过一次 `install_shortcuts.bat` 之后，
> 它们的目标都是**微软签名的 `schtasks.exe`**，双击不会再弹任何确认框。

> **本机踩过的坑（2026-10-13 / 10-14）**
> - 入口一律用**快捷方式**（`.lnk` 由资源管理器直接处理，不依赖文件关联）。本机文件关联实测
>   （2026-10-14）：`.bat` = `batfile`（`"%1" %*`，能双击）、`.py` = `py.exe "%L" %*`、
>   `.pyw` = `pyw.exe "%L" %*`。注意 `py.exe` 用的是「默认 Python」，**不一定带 tkinter**，
>   所以 `以管理员运行.pyw` 会自己再找一个带 tkinter 的解释器重开。
>   但 `.lnk` 一旦打上「以管理员身份运行」标志、目标又是「未知发布者」的 `pythonw.exe`/`.pyw`，
>   Windows 就会在双击的瞬间弹 `打开文件 - 安全警告`——**这就是后来改成绕计划任务的原因**（见 三.0）。
> - `run_auto_daily.bat` 曾经是 UTF-8 存中文注释，`cmd.exe` 按 936 解码会把文件吃成一行；
>   现在已是 ANSI/GBK 编码（`run_admin.vbs` 同理）。`.ps1` 里要写中文则必须存成**带 BOM 的 UTF-8**。

---

## 一、为什么「不需要点」

三个工具各自的「开始」按钮，背后其实都是一个可以命令行调用的入口 —— 编排器直接调那个入口，
所以根本不出现需要点的窗口：

| 阶段 | 编排器实际执行的命令 | 为什么不需要点 |
|---|---|---|
| 1. 绝区零 | `...\ZenlessZoneZero-OneDragon-v2.4.6-Full-Environment\.venv\Scripts\python.exe -m zzz_od.application.zzz_application_launcher`（含 `PYTHONPATH=<安装根>\src`） | 这就是 OneDragon「启动一条龙」按钮背后跑的东西（GUI 只是外壳）。它自己打开绝区零、登录、跑完日常、退出程序 |
| 2. 终末地 | `F:\Tools\MaaEnd-win-x86_64-v2.11.0\MaaEnd.exe` | 它的配置里 `settings.autoRunOnLaunch=true` + `autoStartInstanceId` 指向实例「全套日常」，**启动即自动开跑**；它自己拉起终末地游戏。**建议在 MXU 的任务列表最后加一个内置的『结束进程』→『自己』**，跑完就整个退出（编排器把这个退出直接当完成信号） |
| 3. 异环 | ① 预启动：`...\data\apps\ok-nte\python\python.exe -m ok run_task LauncherTask -c src.config:config`（工作目录 `...\working`，拉起启动器并点掉「开始游戏」）；② 正式启动：`F:\Tools\ok-nte\ok-nte.exe -t 2 -e` | ① `LauncherTask` 是 ok-nte 内部那个隐藏的「Start Game」任务（`onetime_tasks` 第 1 个）：它启动配置里的启动器、截启动器窗口、用图像识别点掉「开始游戏」、等游戏窗口就绪，然后自己退出（不等 `-e`，所以不会顺手关游戏）；② `ok-nte.exe -t 2 -e` 是 **ok-nte 官方文档写明的命令行用法**（`repo\docs\zh-CN\guides\quick-start.md` →「命令行参数」：启动后自动执行第 2 个任务=日常任务，任务完成后自动退出程序）。它的配置里 `windows.start_exe=False`（它自己不开游戏），所以游戏必须由 ① 先开起来 |

每个阶段结束后，编排器会：**结束自己启动的那个进程（按 PID，绝不会拿 `python.exe` 去乱猜）**
→ 再按配置清理关联进程（游戏本体、`OneDragon-Launcher.exe`、异环关掉后弹出的 `NTELauncher.exe` 等）
→ 进入下一阶段。

全部跑完后：弹窗（`on_all_done.message`）→ 默认 60 秒倒计时 → 关机；
倒计时期间在界面点 **「取消关机」** 可以中止。

### 界面按钮

| 按钮 | 作用 |
|---|---|
| ▶ 开始执行 | 开始（`--auto` 时启动后 5 秒自己开始） |
| ✔ 我已点击开始 | 仅当某阶段 `manual_start.enabled=true` 时才需要（默认三个阶段都不用） |
| ⏭ 跳过当前阶段 | 当前阶段卡住时直接进下一阶段 |
| ■ 停止 | 停止整个编排（已启动的工具不会被自动关掉） |
| ⚙ 设置 | 打开设置菜单：几点跑 / 跑完干什么 / 要跑哪些游戏（见下） |
| 取消关机 | `shutdown /a`，取消已排定的关机并停止流程 |

### ⚙ 设置（不想手改 JSON 就点这里）

界面上点 **⚙ 设置**，三块内容，改完点「保存」就写回 `config.json`（旧文件自动备份成
`config.json.bak`），**不用重启程序**：

**① 定时运行** —— 勾上「每天自动运行」+ 填时间（24 小时制 `HH:MM`），保存时自动注册/更新
Windows 计划任务 `AutoDailyWolWake`；取消勾选再保存就会把任务删掉。旁边还会显示当前任务状态
（已注册 / 未注册、下次运行时间）。也可以先点「立即写入计划任务」马上生效。

> ⚠️ **关机与唤醒的关系**：计划任务的「唤醒定时器」只能把**睡眠/休眠**的电脑叫醒，
> **叫不醒已经关机的电脑**。所以「跑完自动关机」和「第二天到点自动开机跑」这两个愿望是冲突的：
> 关机之后 07:30 那天任务不会自己跑（`StartWhenAvailable` 会在你下次开机后补跑一次，就像
> 2026-10-14 早上那样）。想真正无人值守，得让跑完的动作是「休眠」（需要在管理员下执行一次
> `powercfg /hibernate on` 打开休眠），或者去 BIOS 里开 RTC 定时开机。

**② 全部跑完之后** —— 下拉选 **什么都不做 / 关机 / 休眠 / 睡眠 / 重启**，配倒计时秒数，
以及是否先弹提示框。这就是「运行后是否关机」的开关，随时可改。

**③ 要跑哪些游戏（顺序 = 从上到下）** —— 每个阶段一行：
- **启用/停用**：退坑了某个游戏就取消勾选（数据都留着，随时能勾回来）；
- **上移/下移**：调整顺序；
- **删除**：从编排器里移除（只是不再跑它，不会卸载工具本体）；
- **新增游戏…**：插入一个带全部字段的模板阶段（默认不启用），填好再勾选启用。
- **加回预设阶段…**：误删了某个阶段（比如异环）点这个 —— 它按同目录 `stage_presets.json`
  里的定义把**缺的那个阶段原样加回来**（名字完全一致才算已存在，所以不会重复加）。

改完点「保存」，主界面的阶段表会立刻跟着更新。

### 单实例保护

程序启动时会写 `auto_daily.lock`（内容是自己的 PID）。如果锁文件里的进程还活着，
**第二次启动会直接拒绝**并在界面弹提示 —— 这条流水线会关机，绝不能让两个实例各跑一遍、
各排一个关机倒计时。程序退出时会自己删锁；被强杀后残留的锁会被下次启动自动识别为过期并覆盖。

---

## 二、跑之前要满足的条件

1. **管理员权限**（必须）：一条龙要操作游戏窗口、MaaEnd 的 `Win32-Front` 控制器要注入、
   `taskkill` 和 `shutdown` 都要管理员。用 `.lnk` / `以管理员运行.pyw` 启动就满足了。
2. **三个游戏账号都处于「脚本能自己登录进去」的状态**（脚本靠自家 OCR 点登录）。
3. **绝区零**：`F:\miHoYo Launcher\games\ZenlessZoneZero Game\ZenlessZoneZero.exe` 存在即可（一条龙自己开）。
4. **终末地**：MaaEnd 的实例名必须是 **「全套日常」**、且该实例的控制器是 `Win32-Front`
   （游戏路径 `F:\Hypergryph Launcher\games\Endfield Game\Endfield.exe`）。
   改过实例名的话，要么改回来，要么把 `config.json` 阶段 2 的 `args` 改成
   `["--autostart", "-i", "你的实例名", "--quit-after-run"]`。
5. **异环**：`F:\Neverness To Everness\NTELauncher\NTEGame.exe` 要存在（ok-nte 配置里
   的 `Launcher Path`，`pre_launch` 会借 ok-nte 的 `LauncherTask` 用它开游戏）。
   异环**不能**直接跑 `HTGame.exe`：实测窗口只活 15 秒就被踢掉（ok-nte 接着报
   `PostMessage error ... 无效的窗口句柄` / `Received an empty or None frame`），
   必须经启动器。启动器上那个「开始游戏」按钮由 ok-nte 自己点（图像识别），不用人点。
6. **别的最小化**：游戏窗口不能最小化（截图采集需要窗口可见）。

---

## 三、怎么用

### 0. 第一次用：双击 `install_shortcuts.bat`（只做一次）

双击本目录的 **`install_shortcuts.bat`** → 它自己请求管理员 → 建好 3 个计划任务，
并把程序目录 + 桌面的快捷方式全部重建为「调用 `schtasks.exe`」的形式
（也可以右键 `install_shortcuts.py` → 以管理员身份运行，效果一样）。

| 计划任务 | 动作里的参数 | 用途 |
|---|---|---|
| `AutoDailyWolWake` | `--auto --from-task` | 每天 **07:30** 定点唤醒跑（**唯一**会执行关机/休眠的一轮） |
| `AutoDailyNow` | `--auto --manual` | 立刻全自动跑一轮（跑完**不**碰电源） |
| `AutoDailyManual` | `--manual` | 只开界面，自己点「开始执行」（跑完**不**碰电源） |

**为什么入口要绕计划任务（这是在修「安全警告」）**：以前桌面快捷方式是「带管理员标志 + 指向
`pythonw.exe` / `.pyw`」的，Windows 点它的那一瞬间要提权一个「未知发布者」的目标，于是弹

```
打开文件 - 安全警告
你要打开此文件吗?   名称: …\启动游戏日常编排器.lnk   发行商: 未知发布者   类型: 快捷方式
```

（这个框的原文是我用窗口探针实测抓到的）。自己编译一个 exe 能绕过它，却会撞上 Defender
SmartScreen 的「Windows 已保护你的电脑」。现在快捷方式只调用**微软签名**的
`C:\Windows\System32\schtasks.exe`（自身不请求提权），提权交给计划任务的 `RunLevel=Highest`
完成 —— 和已经跑了很久的 07:30 定时任务一样，**双击它不会再有任何确认框**。

装完可以核对：

```powershell
schtasks /query /tn AutoDailyNow /v /fo list      # 看状态 / 上次运行结果
schtasks /run   /tn AutoDailyManual              # 手动触发一次「只开界面」
```

### 关于图标（不绑定任何工具）

桌面/文件夹里那几个快捷方式、以及程序自己的窗口图标，用的都是本目录的
`auto_daily.ico`（一个清单+对勾的小图标），**不引用 ok-nte / MaaEnd / OneDragon 的任何 exe 图标**。

- 原因：图标绑到别人的 exe 上，那个工具一删/一改名，图标就变成白纸；也没必要让编排器顶着
  别的工具的商标。所以 `install_shortcuts.py` 现在把 `IconLocation` 指向 `auto_daily.ico`。
- 想换图标：直接替换 `auto_daily.ico`（同名覆盖），再双击一次
  `install_shortcuts.bat` 让快捷方式重新指一遍即可（窗口图标下次启动就生效）。
- `auto_daily.ico` 丢了也不影响功能：快捷方式会退回用 Python 解释器的图标，窗口用系统默认图标。

### 1. 手动跑（最常用）

- **只想立刻跑一次**：双击桌面「一键日常」→ 计划任务 `AutoDailyNow` 拉起 → 开界面并 5 秒后自动开跑
  （跑完只弹提示，**不关机**）。
- **要盯着看、或者改设置**：双击桌面「游戏日常编排器」→ 计划任务 `AutoDailyManual`，只开界面，
  点「▶ 开始执行」（想连这一下都不点，就加 `--auto`）：

```powershell
& 'F:\Tools\ok-nte\data\apps\ok-nte\python\python.exe' 'F:\Deepseek Garbage\02_auto_daily\orchestrator\auto_daily.py' --auto
```

### 2. 开机时跑

把入口快捷方式丢进
`%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup`（或把 `--auto` 写进计划任务的触发器）。

### 2.5 取消定时（不想让它自己跑的时候）

界面 **⚙ 设置 → ① 定时运行** 取消勾选「每天自动运行」→ 保存，程序会调用
`setup_schedule.ps1 -Remove` 删掉 `AutoDailyWolWake`。

> 2026-12-15 修过一个问题：以前这个脚本用 `-ErrorAction SilentlyContinue` 吞掉了权限错误，
> 非管理员时**任务其实还在、界面却显示已取消**（config 里也写成了 `schedule.enabled=false`），
> 于是每天 07:30 照跑。现在删完会用 `schtasks /query` 复核一遍，没删掉就明确报
> 「删除计划任务失败（多半是权限不足）」。手动核对：
> ```powershell
> schtasks /query /tn AutoDailyWolWake      # 不存在 = 已取消
> ```
> 「一键日常 / 游戏日常编排器」两个快捷方式用的按需任务（`AutoDailyNow` / `AutoDailyManual`）
> 没有触发器，不受影响。

### 3. 定点唤醒电脑自动跑（无人值守）

运行 `install_shortcuts.bat`（或 `setup_schedule.ps1 -At HH:MM`）会注册下面这个任务：

| 项 | 值 |
|---|---|
| 任务名 | `AutoDailyWolWake` |
| 触发器 | 每天 **07:30**（`StartBoundary` 2026-10-13T07:30:00+08:00） |
| 动作 | `F:\Tools\ok-nte\data\apps\ok-nte\python\pythonw.exe "F:\Deepseek Garbage\02_auto_daily\orchestrator\auto_daily.py" --config "…\config.json" --auto --from-task` |
| 工作目录 | `F:\Deepseek Garbage\02_auto_daily\orchestrator` |
| 运行身份 | 当前登录用户，`RunLevel = Highest`，`LogonType = Interactive` |
| 唤醒 | `WakeToRun = True`（settings 上，不是 trigger 上）；`AllowHardTerminate = True`；超时 8 小时；`MultipleInstances = IgnoreNew`；失败重试 2 次/5 分钟 |

已核对 `powercfg /waketimers` 能看到它：
`计时器在 7:29:31 过期（2026/10/14）。原因: Windows 将执行"NT TASK\AutoDailyWolWake"计划的任务，该任务请求唤醒计算机。`

任务能不能真的“以最高权限、在已登录的会话里、不起黑框”把程序拉起来，用一个临时任务
（`AutoDailyWakeTest`，跑完即删）实测过：`LastTaskResult = 0`，探针里读到
`stdout_is_none=True`（证明 pythonw 无控制台也能跑，日志走 `auto_daily.log`）。

重新注册 / 换时间 / 查看 / 删除：

```powershell
# 管理员 PowerShell，在 auto_daily 目录下（脚本会自己找目录，也可以显式 -ScriptDir）
powershell -ExecutionPolicy Bypass -File .\setup_schedule.ps1 -At 07:30
powershell -ExecutionPolicy Bypass -File .\setup_schedule.ps1 -Show
powershell -ExecutionPolicy Bypass -File .\setup_schedule.ps1 -Remove
```

**本机电源现状（`powercfg /a`，2026-10-13 查）**：只有 `待机 (S0 低电量待机)`；
`待机 (S3)` 被 S0 顶掉、**休眠没启用**。待机超时：交流电 = 从不、电池 = 10 分钟；
关屏超时：交流电 = 45 分钟。所以：

- 交流电供电时这台机器本来就不会自动睡，到点任务照样跑（也照样会弹窗+关机）。
- 你要它“睡”，是 `待机(S0)`，唤醒定时器能把它叫起来（上面 `/waketimers` 已经看到）。
- **关机状态它叫不醒**——那要靠 BIOS 的 RTC 定时开机或 Wake-on-LAN，计划任务做不到。
- 想用「休眠」：先 `powercfg /hibernate on`（管理员），再重跑一次 `setup_schedule.ps1`。
- ⚠️ 唤醒后如果停在**锁屏**，游戏可能不渲染、截图可能全黑。建议把
  「设置 → 账户 → 登录选项 → 需要登录」设为**从不**（本机 `ConsentPromptBehaviorAdmin=0`，
  提权本身是静默的，不会卡在 UAC 上）。

### 4. 命令行参数

```
python auto_daily.py [--config config.json] [--auto] [--only N] [--check] [--no-elevate]
                     [--from-task | --manual] [--update-only]
   --auto        启动后 5 秒自己开始（无人值守用）
   --only N      只跑第 N 个阶段，并自动关掉收尾的弹窗/关机（单独实测某个阶段用）
   --check       只校验配置并打印每个阶段会执行什么（含「来源」判定结果），不启动界面
   --no-elevate  不要自提权（调试用）
   --from-task   这一轮是**计划任务到点**拉起的：跑完才执行『跑完之后』里的关机/休眠
   --manual      这一轮是**人点的**：跑完绝不碰电源，只弹提示
   --update-only 只把三个工具升到最新，然后退出（不开界面、不跑日常）
```

`--update-only` 就是手工跑一遍「更新流程」，装完新版再开界面/再去跑日常：

```powershell
python auto_daily.py --update-only
```

**「手动 vs 到点」是怎么判定的**（`--from-task` / `--manual` 都不给时）：看父进程 ——
父进程是 `svchost.exe` / `taskhostw.exe` 这类任务宿主就当作「到点」，否则当作「手动」。
所以就算哪天计划任务的参数被清掉了，它仍然会关机；而人从任何地方双击/命令行跑的都不会关。
`--check` 会把判定结果打印出来：

```
来源: 手动（跑完不碰电源）   父进程=powershell.exe
```

顺带一提：`--only N` 本身就会关掉收尾动作，所以拿它单独测阶段时既不会弹窗也不会关机。

单独测某个阶段（本机实测踩过的坑：界面每次点「开始执行」都会重新读 `config.json`，
所以 `--only` 的过滤必须在读完配置之后再套一次 —— `apply_only()` 现在两处都调了）：

```powershell
python auto_daily.py --check --only 1            # 先看它要跑什么
python auto_daily.py --auto  --only 1            # 只跑绝区零，不关机
```

### 5. 自测（改完代码先跑这个）

```powershell
python selftest.py
```

用无害的假阶段验证「启动进程 → 日志新增 → 命中完成标记 → 推进下一阶段 → 超时判失败 →
禁用阶段跳过 → 收尾事件」整条链路，最后打印「结论: 通过」。

---

## 四、config.json 字段说明

顶层：

| 字段 | 含义 |
|---|---|
| `title` / `window_size` | 窗口标题、初始尺寸 |
| `auto_start_delay_sec` | 带 `--auto` 时延迟几秒自动开始 |
| `updates` | 开跑前检查三个工具的新版本（默认 `apply=false`：**只报告、不安装**；要真装用 `--update-only`）。详见「四之二、更新流程」 |
| `stages` | 阶段数组，**数组顺序就是执行顺序** |
| `on_all_done` | 全部完成后的行为 |

阶段（`stages[i]`）：

| 字段 | 含义 |
|---|---|
| `name` / `description` | 界面显示名 / 说明 |
| `enabled` | `false` 则整个阶段跳过 |
| `cmd` / `path` / `args` / `cwd` | 启动什么（`cmd` 是完整命令数组，优先；否则用 `path` + `args`）。`cmd` 为空数组 = 本阶段不启动任何进程，只监测日志 |
| `env` | 追加/覆盖的环境变量（绝区零阶段用它传 `PYTHONPATH`） |
| `pre_launch` | `{cmd, cwd, env, if_not_running, wait_sec, wait_until_exit, wait_timeout_sec}`：正式启动前先跑一次（异环用它借 ok-nte 的 `LauncherTask` 开游戏）。`if_not_running` 里的进程已在跑就跳过，避免重复开游戏；`wait_until_exit` 表示等这个前置命令自己跑完（配 `wait_timeout_sec`，超时就继续往下走） |
| `require_window` | `{class_contains, title_contains, hint, timeout_sec, poll_sec, proceed_after_sec}` 游戏窗口门禁。`proceed_after_sec` 到点还没等到就先继续（不阻塞全链） |
| `relaunch_if_quick_exit` / `quick_exit_sec` | 工具启动后很快以**非 0**退出时自动再拉一次（次数/多少秒内算「很快」，默认 120 秒）。**阶段 1 开了 1 次**：OneDragon 自更新后偶尔会当场退出等重启，这不是真失败 |
| `kill_before_launch` | 启动前先清掉残留的旧实例。写 `{names: [...], cmdline_contains: [...], cmdline_images: [...]}`：`names` 按进程名杀；`cmdline_contains` 只对 `cmdline_images`（默认 `python.exe`/`pythonw.exe`）生效，避免误杀同名的编排器自己。**异环阶段必须开** —— ok-nte 是单实例的，旧实例没退干净时新实例会被它接管，既不跑日常也不写日志（见「六、已知限制」） |
| `wait_window` / `wait_window_before_launch_sec` | 等工具自己的窗口出现（只记日志）；游戏窗口出现后、启动工具前多等几秒 |
| `log_file` / `log_dir`+`log_glob` | 监测哪个日志。`log_glob` 会每个轮询周期重新挑最新的文件，自动跟随按日期轮转的日志 |
| `success_patterns` | **正则数组**，命中任一即判定日常完成 |
| `failure_patterns` / `failure_min_sec` | 命中失败标记即判失败；`failure_min_sec` 是宽限期（这之前的失败行只记告警，继续观察） |
| `manual_start` | `{enabled, hint, prompt_after_sec}` 需要人工点工具界面的阶段（默认三个阶段都是 `false`） |
| `timeout_sec` / `idle_timeout_sec` / `poll_sec` | 硬超时 / 日志多久没新增算停滞 / 轮询间隔 |
| `settle_sec` / `settle_min_sec` | 命中完成标记后再静默等这么久（期间有新日志就重新计时），确认工具真的收尾了 |
| `settle_max_sec` | **收尾确认的硬上限**。有些工具跑完日常后日志仍在刷心跳（MaaEnd/MXU 就是），「日志静下来了」永远不成立；到上限就强制放行。留空 = 自动取 `settle_sec × 2 + 60` |
| `success_on_process_exit` / `success_on_exit_min_sec` | 工具**自己退出**即算本阶段完成（MaaEnd/MXU 的『结束进程(自己)』就是这样）。`min` 是保护：刚启动没多久就退出（疑似崩溃）不算完成。**只给阶段 2 开了**，因为阶段 3 的 `ok-nte.exe` 只是个外壳、启动约 20 秒就会以 exit code 15 退出，真正的活在它的子进程里 |
| `pause_on_failure` | 失败后是否暂停等人工决定。**三个阶段现在都是 `false`**（无人值守策略：失败不停，继续跑下一个阶段，最后照样弹提示 + 关机），改成 `true` 就恢复「停下等你点继续/重试/停止」 |
| `kill_owned_process` | 收尾时是否结束「本阶段由编排器启动的那个进程」（按 PID，默认 `true`） |
| `close_processes` / `close_extra_processes` | 该阶段完成后要结束的进程名（游戏本体等找不到不报错） |
| `close_wait_sec` / `close_on_failure` | 结束进程后等待秒数 / 失败时是否也关 |

`on_all_done`：

| 字段 | 含义 |
|---|---|
| `enabled` | `false` 则全部完成后什么都不做 |
| `title` / `message` / `show_dialog` | 弹窗内容 / 是否弹窗 |
| `countdown_sec` | 倒计时秒数（`0` = 立即执行） |
| `action` | `shutdown` / `restart` / `hibernate` / `sleep` / `none` |
| `kill_processes` | 关机前顺手清掉的进程（异环关掉后会自动弹出的启动器等） |

> 改完 `config.json` **不用重启程序**：下次点「开始执行」会重新读。
> 校验命令：`python auto_daily.py --check`

---

## 四之二、更新流程（开跑前检查；默认只报告、不安装）

**背景（两次踩坑）**：

1. **2026-10-21 异环失败**：阶段 3 开场刚打完「开始游戏」，ok-nte 撞上它自己的自动更新
   （v1.4.15 → v1.4.16）。更新期间它**一行日志都不写**，编排器等到 30 分钟判「停滞」把进程杀掉。
2. **2026-10-24~26 绝区零失败 + 异环又被挡住**：我一开始让编排器「开跑前先升级」，结果
   - 刚 `git pull` 完 OneDragon 就立刻拉起它 → 它的启动器当场 **exit code=1**（3 秒内）退出；
   - ok-nte 用 `--update-to-version` 升级时**把界面实例一起拉起来**，那个实例赖着不走，
     阶段 3 再启动就被它接管 —— 既不跑日常也不写日志。

**所以现在的策略是：开跑前只「检查」并写日志，不主动装。** 两个工具本来就会在启动时自己更新：

| 工具 | 开跑前（默认） | 什么时候真更新 |
|---|---|---|
| ok-nte | 只读 `git ls-remote --tags --refs https://cnb.cool/BnanZ0/ok-nte-update.git` 比版本 | 它自己的 pyappify 启动器每次启动都会 `git fetch` 自更新；`--update-only` 也可手动装 |
| OneDragon | `git ls-remote` 比远端哈希（不 pull） | 它的 `python_launcher_framework` 每次启动都会自己 `git fetch` 并切分支 |
| MaaEnd(MXU) | 只查 GitHub releases 报版本 | 整包替换会覆盖 MXU 配置，永远只提醒、不自动装 |

`updates.apply` 默认 **`false`**＝只报告。想真的装一遍（包括 ok-nte 那种要调启动器的），手动跑：

```powershell
python auto_daily.py --update-only
```

`--update-only` 会走 `force=True`：该 pull 的 pull、该调启动器更新就更新，**装完还会把启动器
顺带拉起的 ok-nte 界面实例清掉**，免得留个「占位的旧实例」把后面的日常顶掉。

其它保险：

- **失败策略**：任何一步没成功只记日志，**照样开跑**；整个更新阶段最多占 `total_timeout_sec`
  （默认 1800 秒），超时就让更新线程留在后台、主流程先往下跑。
- **工具自更新时别误杀**：阶段 3 的停滞判定会看 ok-nte `app.json` 里 `update_state` 是不是
  `updating`，是就额外宽限 `self_update_grace_sec`（默认 900 秒）。
- **启动就退的重试**：阶段 1 开了 `relaunch_if_quick_exit: 1` —— 工具在 `quick_exit_sec`
  （默认 120 秒）内以非 0 退出时，自动再拉一次（OneDragon 自更新后偶尔需要这样）。

**异环（ok-nte）不自动更新 —— 先跑老版本**（2026-10-27 加）：

ok-nte 的启动器默认 `AUTO_UPDATE`：**没开 Clash 时它启动时自动更新会失败，然后整个应用直接不启动**
（它自己的错误文案是 `cannot be started because its update to … failed`），异环日常当场白跑。
所以现在每次跑阶段 3 之前会做两件事：

1. 把 `data\apps\ok-nte\app.json` 里的 `update_method` 钉成 `MANUAL_UPDATE`
   （只改这一个字段，第一次改之前会留 `app.json.bak-manual`）；
2. 启动时再补一个环境变量 `PYAPPIFY_UPDATE_METHOD=MANUAL_UPDATE`。

效果：**有新版也照常跑现有版本**，不会再因为「更新失败」把整轮日常顶掉。
要更新时自己来：开着 Clash Verge → 在 ok-nte 界面点『更新』，或者跑

```powershell
python auto_daily.py --update-only
```

（ok-nte / OneDragon 的下拉都要走 GitHub / cnb.cool，国内直连基本不通，所以更新前记得开代理；
`updates.http_proxy` 填 `http://127.0.0.1:7897` 就是 Clash Verge 的默认混合端口。）

`updates` 子字段：

| 字段 | 含义 |
|---|---|
| `enabled` / `apply` | 是否开跑前查更新 / 查到新版是否真的装（**默认 `false` = 只报告**） |
| `total_timeout_sec` | 整个更新阶段最多占用多久 |
| `http_proxy` | 走代理下载时填，例如 `http://127.0.0.1:7890` |
| `oknte.exe` / `app_json` | ok-nte 启动器路径、它的 `app.json`（读当前版本、看是否正在更新） |
| `oknte.repo` / `git_url` | 只读查版本用的 git 仓库与远端（默认 cnb.cool，国内直连） |
| `oknte.number_versions` / `release_only` | 问最近几个版本 / 是否只算正式版 |
| `onedragon.path` / `remote` / `branch` / `apply` | OneDragon 仓库位置、远端分支、是否允许 pull |
| `maaend.path` / `repo` / `check_only` | MXU 目录、GitHub 仓库（`check_only` 保持 `true`） |

---

## 五、怎么认出「日常跑完了」

判定全靠日志标记（都已对真实日志核对过）。程序在启动某阶段时**先记住日志当前位置**，
之后只读新增内容，所以不会把上一次运行留下的旧标记误判成完成。

| 阶段 | 日志文件 | 完成标记 |
|---|---|---|
| 绝区零（一条龙） | `F:\Tools\ZenlessZoneZero-OneDragon-v2.4.6-Full-Environment\.log\log.txt` | `指令[ 一条龙 ] 执行成功 返回状态 全部结束`，以及应用组最后一条 `指令[ 通知 ] 执行成功 返回状态 成功` |
| 终末地（MaaEnd） | `F:\Tools\MaaEnd-win-x86_64-v2.11.0\debug\20??-??-??-*.log` | `tasks-completed`（整轮日常完成，一轮只出现一次；失败是 `tasks-stopped`） |
| 异环（ok-nte） | `F:\Tools\ok-nte\data\apps\ok-nte\working\logs\ok-script*.log`（按日期轮转，自动跟最新） | `结束执行日常任务`（同一毫秒还有 `状态: ✅ 执行完成`；失败是 `状态: ⚠️ 执行结束, 存在失败`） |

工具升级后改了措辞就改 `config.json` 里对应的 `success_patterns`。手工确认：

```powershell
Select-String -Path 'F:\Tools\ok-nte\data\apps\ok-nte\working\logs\ok-script*.log' -Pattern '结束执行日常任务'
```

---

## 五之二、失败怎么办（无人值守策略）

- 会被判成「本阶段未成功」的三种情况：① 脚本自己在日志里报失败（例如异环跑完是
  `状态: ⚠️ 执行结束, 存在失败`，通常是某个子任务没找到界面按钮，属于偶发）；
  ② 等待超时（默认 3 小时）；③ 日志长时间不增长（停滞）。
- 处理方式：**不停下等人，直接继续跑下一个阶段**，最后照样弹提示 + 倒计时关机。
  一个游戏失败不会拖住后面两个。
- 弹窗里会写清哪些阶段没成功；`auto_daily.log` 里也有一行
  `[run] 执行结束  未成功的阶段: …`，失败原因在该阶段那几行 `<failed>`／`[error]` 上。
- 想改回「失败就停下，等人选 继续/重试/停止」：把对应阶段的 `pause_on_failure` 设回 `true`。

**第二天早上怎么看结果**：打开 `auto_daily.log`，末尾几行就是结论——
`执行结束  所有启用的阶段都已成功` 或 `执行结束  未成功的阶段: …`；
每个阶段还有 `阶段结束: <名字> -> 成功/未成功`。

---

## 六、已知限制 / 排错

- **必须管理员**：非管理员时 `OneDragon-Launcher.exe` 会自提权失败直接退出（exit code -1）；
  MaaEnd 的 exe 在注册表里带 `RUNASADMIN` 兼容性标记，非管理员根本拉不起来
  （`The requested operation requires elevation`）。
- **工具更新**：开跑前会先把三个工具升到最新（见「四之二、更新流程」），只有 MaaEnd 整包不自动装。
  2026-10-21 第三项失败就是「ok-nte 跑到一半自己更新、期间不写日志被当成卡死」造成的，所以更新
  现在提前到开跑之前做；真要手工升，`python auto_daily.py --update-only`。国内直连 GitHub 失败时
  给 `updates.http_proxy` 填代理（ok-nte 走 cnb.cool，不受影响）。
- **单实例**：见上文。被强杀后若锁文件残留，删掉 `auto_daily.lock` 再启动。
- **异环「有新版但没网 → 没跑日常」**：见上一节。现在阶段 3 会把 ok-nte 钉成手动更新，有新版也先跑老版本；更新留给你开着 Clash 时手动做。
- **绝区零阶段「启动 3 秒后 exit code=1」**（2026-10-24~26）：这是 OneDragon 的启动器在自检代码状态。它每次启动都会自己 `git fetch`，如果代码刚被**外部** `git pull` 改过，它会当场退出等重启。所以 `updates.apply` 默认是 `false`（不替它 pull），并且阶段 1 配了`relaunch_if_quick_exit: 1` 自动再拉一次。
- **异环「看起来在跑、其实没跑」/ 一开跑就冒出 ok-nte 窗口**（2026-10-24 踩的坑）：
  ok-nte 是**单实例**工具。如果之前留了个没退干净的实例（比如上一次升级后它自己把界面拉起来了、
  或者你手动开过没关），那么 `ok-nte.exe -t 2 -e` **只会把命令交给那个旧实例**，然后自己
  exit code=0 退出 —— 新实例根本不会跑日常，`ok-script.log` 一行都不写，最后被判「日志 30 分钟
  无更新 → 停滞」。现在的处理：
  1. 阶段 3 的 `kill_before_launch` 会在启动前把残留的 `ok-nte.exe` 和它拉起的
     `apps\ok-nte\working` 里的 python 进程清掉（只认 python 镜像名，不会误杀编排器自己）；
  2. 更新流程查版本改成**只读 git tag**，不再调 `ok-nte.exe --get-version-list`
     （实测那个调用会顺手触发它自己的自动更新、甚至把界面拉起来）；
  3. 升级完成后也会顺手清掉升级时拉起的实例。
  手工排查同理：任务管理器里若有 `ok-nte.exe` 或命令行带 `apps\ok-nte\working` 的
  `python(w).exe`，先全部结束再跑。
- **日志里出现 `Game launch or capture initialization is incomplete; skipping task`**（异环）：
  游戏还没起好（ok-nte 在无游戏时会空转重试）。编排器已经用 `pre_launch` 借 ok-nte 的
  `LauncherTask` 点掉启动器的「开始游戏」并等游戏窗口；若仍反复出现，把阶段 3 的
  `pre_launch.wait_timeout_sec` 调大，或先手动把游戏开起来（`if_not_running` 会自动跳过预启动）。
- **异环启动器要人手点「开始游戏」**：不用，交给 ok-nte 的 `LauncherTask`（图像识别点击）。
  实测 2026-10-13：21:59:41 起 `LauncherTask` → 22:00:09 游戏窗口出现 → 22:00:24 任务自己结束（退出码 0），
  全程无人工点击、无 GUI。
- **直接跑 `HTGame.exe` 会被踢**：实测窗口出现约 15 秒后消失，随后 ok-nte 报
  `PostMessage error ... (1400, 'PostMessage', '无效的窗口句柄。')` 和
  `Received an empty or None frame. Skipping...`。所以异环必须走启动器（`LauncherTask`）。
- **一条龙自己会把绝区零关掉**：正常现象，收尾还会再清一次 `ZenlessZoneZero.exe`。
- **异环这一步会看到 `启动器进程已退出（exit code=15）`**：正常。`ok-nte.exe` 只是
  PyAppify 外壳，它把真正的界面进程（`pythonw.exe`）拉起来后自己就退出了；编排器
  照样靠日志标记判完成，`-e` 会让界面进程自己退出，所以**不要**把 `pythonw.exe` 加进
  `close_processes`（编排器自己从快捷方式启动时就是 `pythonw.exe`，按名字杀会自杀）。
- **异环跑完会弹出启动器**：`on_all_done.kill_processes` 和阶段 3 的 `close_extra_processes`
  里已经列了 `NTELauncher.exe` / `NTEGame.exe` / `NTEBrowser.exe` / `NTEUpdate.exe` / `NTEWebBooster.exe`。
- **没人点「我已点击开始」会怎样**：默认三个阶段都不需要点击（`manual_start.enabled=false`）；
  真开了这个开关的阶段，超时后会提醒你，再按 `idle_timeout_sec` 判定停滞并暂停等你处理。
- **日志按日期换文件**：程序每个轮询周期重新挑最新日志，跨零点也不会漏标记。
- **运行中别关窗口**：关掉界面会停止编排（已启动的游戏/工具不会被回收），系统不会自动关机。
- **没弹窗？** 弹窗是独立 PowerShell 进程发的 MessageBox，被前台全屏游戏盖住时按 Alt+Tab，
  或把 `show_dialog` 设成 `false`、只留关机倒计时。
- **想临时只跑一个游戏**：`--only N`，或者把别的阶段 `enabled` 设成 `false`。

---

## 七、加一个新游戏 / 退坑一个游戏

编排器不关心「游戏」是什么，它只认**一个阶段**：**用什么命令启动、看哪个日志的哪一行算跑完、
跑完关掉哪些进程**。所以加游戏 = 加一个阶段。

### 退坑一个（很简单）

界面 **⚙ 设置 → ③ 要跑哪些游戏** → 选中那行 → 「停用」（推荐，数据留着，随时能勾回来）或「删除」。
也可以直接改 `config.json`：把那个阶段的 `"enabled": false`。

> **删错了怎么办**：别急，界面 ③ 里还有 **「加回预设阶段…」** —— 它读同目录的
> `stage_presets.json`（里面存着三个阶段跑通过的完整定义），把缺的那个原样加回来，
> 加完点「保存」就行。（2026-10-24 就有人把异环删了加不回来，这个按钮就是为这个加的。）
> 如果连 `stage_presets.json` 也被删了，`config.json.bak` 是上次保存前的备份，里面通常还有。

### 加一个（三步）

**第 1 步：先在界面上拿到模板。** 打开 **⚙ 设置 → ③ 要跑哪些游戏 → 新增游戏…**，它会往
`config.json` 的 `stages` 里插一个**字段齐全但未启用**的阶段（名字叫「新游戏（模板）」）。

**第 2 步：照着下面这张表把字段填上。** 表里每一项的详细含义见第四节；最关键的是这五个：

| 字段 | 填什么 | 怎么搞到 |
|---|---|---|
| `cmd` | 启动命令的数组。**能命令行启动就用命令行**（这才是「不需要点」的根源）；只能开 GUI 才用 `path` | 看那个工具的 README / `--help` / 官方文档的「命令行参数」一节。ok-nte 就是这么找到 `ok-nte.exe -t 2 -e` 的 |
| `pre_launch` | （可选）先跑一条会自己结束的命令，再等几秒。比如「启动器需要人点开始游戏」就用工具自己的点击任务 | 同上；`if_not_running` 填游戏进程名，可以避免游戏已经开着时重复启动 |
| `log_dir` + `log_glob`（或 `log_file`） | 监视哪个日志文件的**最新那个** | 打开工具跑一次，看它会往哪个目录写日志。`log_glob` 用通配符（如 `20??-??-??-*.log`），跨日期换文件也不会漏 |
| `success_patterns` | **只有本轮跑完那一刻才会出现**的那一行（正则） | 跑完之后 `Select-String -Path <日志> -Pattern <你猜的词>` 看它出现几次：**整轮只出现 1 次**才好用；一天里出现多次的（心跳、进度）不能用 |
| `timeout_sec` | 这个阶段最多允许跑多久（秒）；`settle_max_sec` 是「命中标记后最多再确认多久」 | 先照抄别的阶段（10800），实测后调 |

想知道某个游戏窗口长什么样（填 `require_window` 用），跑一下自检工具：

```powershell
& 'F:\Tools\ok-nte\data\apps\ok-nte\python\python.exe' 'F:\Deepseek Garbage\02_auto_daily\orchestrator\list_windows.py' 5 --filter=游戏关键词
```

它会把「窗口标题 + 窗口类名 + 进程名/pid」都列出来，把类名/标题片段填进
`require_window.class_contains` / `title_contains` 即可。

**第 3 步：先只测这一个阶段，别急着接进整条链。**

```powershell
# 只看配置对不对（不启动任何东西）
& 'F:\Tools\ok-nte\data\apps\ok-nte\python\python.exe' 'F:\Deepseek Garbage\02_auto_daily\orchestrator\auto_daily.py' --check
# 真的只跑这个阶段（第 N 个 = 它在列表里的位置，1 起算；这一步不会弹窗、不会关机）
& 'F:\Tools\ok-nte\data\apps\ok-nte\python\python.exe' 'F:\Deepseek Garbage\02_auto_daily\orchestrator\auto_daily.py' --auto --only N
```

`--only N` 会顺便把收尾的弹窗/关机关掉，所以可以放心在白天试。试通了再在设置里勾上「启用」。

> 实测记录（三阶段是怎么定下来的）：
> - 绝区零：`OneDragon-Launcher.exe` 是带 `pyuac` 自提权的外壳、`-o` 会直接退出，
>   所以改成直接用它自带 venv 跑 `-m zzz_od.application.zzz_application_launcher`；
>   完成标记用「`指令[ 一条龙 ] 执行成功 返回状态 全部结束`」，兜底再加「`指令[ 通知 ] 执行成功 返回状态 成功`」。
> - 终末地：`MaaEnd.exe` 配置里 `autoRunOnLaunch=true`，启动即自动跑，完成标记用日志里的
>   `kind: tasks-completed`；因为 MXU 跑完不会自己退出，阶段 2 特意开了
>   `settle_max_sec` 和 `success_on_process_exit`（你在 MXU 任务列表末尾加一个内置的
>   「结束进程 → 自己」，它一退出就被判为完成）。
> - 异环：`windows.start_exe=False`（ok-nte 自己不开游戏），所以用它的隐藏任务 `LauncherTask`
>   点启动器的「开始游戏」，再用官方命令行 `ok-nte.exe -t 2 -e` 跑日常；
>   完成标记用 `结束执行日常任务` / `状态: ✅ 执行完成`。

