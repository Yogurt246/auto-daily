# 游戏日常编排器（auto_daily）

把多个游戏的日常脚本排成一条**全自动流水线**：按顺序启动各自的日常工具 → 等它跑完 → 自动关掉工具和游戏 → 全部结束后弹窗提示（或倒计时关机）。整轮**不需要点任何按钮**。

典型用法：定好时间让电脑自己跑完日常并关机，或者出门前点一下快捷方式，回来看结果。

> 当前示例配置里启用了 **绝区零（OneDragon 一条龙）** 和 **终末地（MaaEnd / MXU）** 两个阶段；
> 预设里还有 **异环（ok-nte）** 阶段，可以在设置窗口里一键「加回预设阶段」。阶段可以自由增删、停用、调序。

---

## 特性

- **全自动、无点击**：直接调用各工具背后的命令行入口（不是模拟点界面），工具自己打开游戏、跑完、退出。
- **阶段可配置**：每个阶段就是一段 JSON（启动命令、日志、完成标记、超时、收尾时关哪些进程…），新增/删除/停用/排序都在界面里点几下完成。
- **完成判定可靠**：按日志**增量**判定（只认本次运行新写出的标记，不会把上次的旧标记当真）；支持收尾静默确认、硬超时、停滞检测（日志多久没动就判卡死）。
- **无人值守的失败策略**：某阶段失败不会卡住整轮，继续跑下一个，最后在弹窗和日志里列出未成功的阶段。
- **手动 vs 定时区分**：计划任务到点那一轮跑完按设置执行关机/休眠；手动启动的轮次**绝不碰电源**，只弹提示。
- **单实例保护**：同一时间只允许一个实例在跑，避免两个倒计时各自关机。
- **更新流程**：开跑前检查三个工具是否有新版本（默认只报告、不安装，避免自己更新把当轮日常顶掉）；需要时 `--update-only` 手动升。
- **纯标准库**：Python 3.12 + tkinter，没有第三方依赖。

---

## 目录结构

```
02_auto_daily/
├─ README.md                 ← 本文件
└─ orchestrator/
   ├─ auto_daily.py          主程序（tkinter 界面 + 编排线程）
   ├─ config.json            所有可调项：阶段、超时、完成标记、收尾动作
   ├─ stage_presets.json     内置阶段模板（设置里的「加回预设阶段」用）
   ├─ install_shortcuts.py   安装入口：注册计划任务 + 重建快捷方式
   ├─ install_shortcuts.bat  双击版（自己请求管理员）
   ├─ setup_schedule.ps1     注册/删除定时运行的计划任务（界面保存时也会调它）
   ├─ selftest.py            自测（假阶段验证整条编排链路）
   ├─ list_windows.py        小工具：列出窗口标题/类名（核对 require_window 用）
   ├─ find_python.ps1        找一个带 tkinter 的 Python
   ├─ run_auto_daily.bat / run_admin.vbs / 以管理员运行.pyw   备用启动器
   ├─ auto_daily.ico         程序图标
   └─ README.md              详细手册（字段含义、坑、排错）
```

运行时会产生 `auto_daily.log`、`auto_daily.lock`、`python_path.txt` 等文件。

---

## 环境要求

| 项 | 要求 |
|---|---|
| 系统 | Windows 10 / 11 |
| Python | 3.12（需要带 tkinter；标准库即可） |
| 权限 | **管理员**（操作游戏窗口、结束进程、`shutdown` 都需要） |
| 每个游戏工具 | 已安装并能自己正常跑完一轮日常（账号保持可自动登录状态） |
| 游戏窗口 | 不要最小化（脚本靠截图/OCR 识别界面） |

示例 `config.json` 里的路径是作者本机的安装位置（`F:\Tools\...`），换机器时把自己的工具路径填进去就行。
`install_shortcuts.py` 会按 `python_path.txt` → 常见路径 → `PATH` 的顺序找 Python，找不到就先跑一次 `find_python.ps1` 或手动写 `python_path.txt`。

---

## 快速开始

1. 把本目录（或 `orchestrator/` 整个文件夹）放到一个固定位置。
2. 编辑 `orchestrator/config.json`，把各阶段的工具路径改成你的安装位置（也可以运行界面后在「⚙ 设置」里改）。
3. 双击一次 `orchestrator/install_shortcuts.bat`（只做一次）：它会请求管理员，注册 3 个计划任务并重建桌面和文件夹里的快捷方式。
4. 想立刻跑一轮：双击桌面「**一键日常（管理员）**」（无界面，自动开跑，跑完只弹提示不关机）。
   想改设置 / 盯着看：双击「**游戏日常编排器（管理员）**」打开界面，点「▶ 开始执行」。
5. 想每天定点自动跑：界面 **⚙ 设置 → ① 定时运行**，勾上「每天自动运行」并填时间，保存即可（会自动注册/更新计划任务）。

装完后可以用下面两条命令核对/手工触发：

```powershell
schtasks /query /tn AutoDailyNow /v /fo list
schtasks /run   /tn AutoDailyManual
```

### 三个计划任务

| 任务名 | 参数 | 用途 |
|---|---|---|
| `AutoDailyWolWake` | `--auto --from-task` | 每天定点自动跑（**唯一**会执行关机/休眠的一轮） |
| `AutoDailyNow` | `--auto --manual` | 立刻全自动跑一轮（跑完**不**碰电源） |
| `AutoDailyManual` | `--manual` | 只开界面，自己点「开始执行」（跑完**不**碰电源） |

快捷方式只调用**微软签名**的 `C:\Windows\System32\schtasks.exe`，由计划任务的最高权限去启动程序 —— 双击时不会弹「未知发布者」的安全警告，也不会弹 UAC。

---

## 命令行

```powershell
python auto_daily.py [--config config.json] [--auto] [--only N] [--check]
                     [--no-elevate] [--from-task | --manual] [--update-only]
```

| 参数 | 作用 |
|---|---|
| `--auto` | 启动后延迟几秒自动开始（无人值守用） |
| `--only N` | 只跑第 N 个阶段，并自动关掉收尾的弹窗/关机 |
| `--check` | 只校验配置，打印每个阶段会执行什么、以及「手动/到点」判定结果，不开界面 |
| `--no-elevate` | 不自提权（调试用） |
| `--from-task` | 这一轮是**计划任务到点**拉起的：跑完才执行关机/休眠 |
| `--manual` | 这一轮是**人点的**：跑完绝不碰电源 |
| `--update-only` | 只把三个工具升到最新，然后退出（不开界面、不跑日常） |

`--from-task` / `--manual` 都不给时，按**父进程**判断：父进程是 `svchost.exe` / `taskhostw.exe`
这类任务宿主就当作「到点」，否则当作「手动」。所以就算计划任务的参数丢了，它仍然会按「到点」处理；人从任何地方跑都不会关机。

常用例子：

```powershell
python auto_daily.py --check               # 看配置是否有效、来源判定
python auto_daily.py --auto --only 1       # 只测第 1 个阶段，不关机
python auto_daily.py --update-only         # 手动升三个工具
python selftest.py                         # 跑自测
```

---

## 工作原理

### 阶段是怎么启动的

| 阶段 | 编排器实际执行的 | 说明 |
|---|---|---|
| 绝区零 | `<OneDragon根>\.venv\Scripts\python.exe -m zzz_od.application.zzz_application_launcher`（`PYTHONPATH=<根>\src`） | 这就是 OneDragon「启动一条龙」按钮背后跑的东西；它自己开游戏、登录、跑完、退出 |
| 终末地 | `MaaEnd.exe` | 配置里 `autoRunOnLaunch=true`，启动即自动开跑；它自己拉起终末地。建议在 MXU 任务列表最后加一个「结束进程(自己)」，跑完整个退出（编排器把这个退出直接当完成信号） |
| 异环 | ① 预启动 `python.exe -m ok run_task LauncherTask -c src.config:config` ② `ok-nte.exe -t 2 -e` | ① 借 ok-nte 自己的 `LauncherTask` 启动启动器、识别并点掉「开始游戏」；② 官方命令行用法：自动跑第 2 个任务（日常），跑完自动退出 |

每个阶段结束后，编排器会结束自己启动的那个进程（按 PID 精确回收，绝不按 `python.exe` 名字乱杀），再按配置清理该阶段的游戏本体等关联进程，然后进入下一阶段。

### 怎么认出「日常跑完了」

程序在启动某阶段时**先记住日志当前位置**，之后只读新增内容，所以不会把上一次的旧标记误判成完成。
完成标记是正则（`success_patterns`），都对着真实日志核对过：

| 阶段 | 日志 | 完成标记 |
|---|---|---|
| 绝区零 | `<OneDragon根>\.log\log.txt` | `指令[ 一条龙 ] 执行成功 返回状态 全部结束`（以及最后一条 `指令[ 通知 ] … 成功` 兜底） |
| 终末地 | `<MaaEnd根>\debug\20??-??-??-*.log` | `tasks-completed`（失败是 `tasks-stopped`） |
| 异环 | `<ok-nte根>\data\apps\ok-nte\working\logs\ok-script*.log` | `结束执行日常任务` / `状态: ✅ 执行完成`（失败是 `状态: ⚠️ 执行结束, 存在失败`） |

工具升级后如果改了措辞，改对应阶段的 `success_patterns` 即可。手工确认：

```powershell
Select-String -Path '...\ok-script*.log' -Pattern '结束执行日常任务'
```

判定后的收尾：命中标记后再静默等 `settle_sec`（有新日志就重新计时，且有 `settle_max_sec` 硬上限，防止工具一直刷心跳永远等不到）；超过 `timeout_sec` 硬超时、或日志 `idle_timeout_sec` 无新增判停滞，都算本阶段未成功。

失败处理（无人值守策略）：**不停，继续跑下一个阶段**，最后弹窗列出没成功的阶段。想改回「失败就停下等人选继续/重试/停止」，把对应阶段的 `pause_on_failure` 改成 `true`。

---

## 更新流程

开跑前会检查三个工具是否有新版，默认 **只报告、不安装**（`updates.apply=false`）。原因是实测「先升级再启动」坑很多：

- OneDragon 刚被外部 `git pull` 完就立刻拉起 → 它的启动器 3 秒内 exit 1（它自己每次启动本来就会 `git fetch`）；
- ok-nte 用启动器接口升级时会把界面实例一起拉起来，那个实例会接管后面的启动（ok-nte 是单实例的），既不跑日常也不写日志；
- ok-nte 默认 `AUTO_UPDATE`，没网时更新失败会直接不启动应用，整轮日常白跑。

所以目前：

| 工具 | 开跑前（默认） | 什么时候真更新 |
|---|---|---|
| ok-nte | 只读比较 git tag 版本 | 启动器默认被强制成 `MANUAL_UPDATE`（阶段 3 启动前自动钉 `app.json`，并传环境变量 `PYAPPIFY_UPDATE_METHOD=MANUAL_UPDATE`），**有新版也照常跑老版本**；要升级手动来 |
| OneDragon | 只比较远端哈希，不 pull | 它自己的启动器每次启动都会 self-update |
| MaaEnd | 只查 GitHub releases 报版本 | 整包替换会覆盖 MXU 配置，永远只提醒 |

需要真的装一遍时（记得开代理，GitHub / cnb.cool 国内直连经常不通）：

```powershell
python auto_daily.py --update-only
```

它会走 `force=True`：该 pull 的 pull、该调 ok-nte 启动器的就调，装完还会把启动器顺带拉起的 ok-nte 实例清掉。
`updates.http_proxy` 可以填代理（Clash Verge 默认混合端口 `http://127.0.0.1:7897`）。

其它保险：更新阶段失败只记日志照样开跑、总时长受 `total_timeout_sec` 限制；ok-nte 自己报告「正在更新」时，阶段 3 的停滞判定额外宽限 `self_update_grace_sec`（默认 900 秒）。

---

## 配置

所有可调项都在 `config.json`，改完**不用重启程序**（下次点「开始执行」会重新读）：

- `stages`：阶段数组，**数组顺序就是执行顺序**；
- `on_all_done`：全部完成后的行为（`shutdown` / `restart` / `hibernate` / `sleep` / `none`、倒计时、弹窗文案）；
- `updates`：更新流程的开关与路径；
- 每个阶段：`cmd/path/args/cwd/env`、`pre_launch`、日志路径、`success_patterns`、`timeout_sec` / `idle_timeout_sec` / `settle_*`、`close_processes` 等。

**每个字段的完整含义、以及踩过的坑，见 [`orchestrator/README.md`](orchestrator/README.md)。**
改完可以用 `python auto_daily.py --check` 校验。

---

## 已知限制 / 排错

- **必须管理员**：非管理员时 MaaEnd 会弹 UAC 拉不起来、OneDragon 也可能直接退出。
- **计划任务只能唤醒睡眠/休眠，叫不醒已关机的电脑**：「跑完自动关机」和「第二天到点自动开机跑」两个愿望冲突；想要无人值守又不用重启，可以让跑完动作选「休眠」（先 `powercfg /hibernate on` 打开休眠），或者 BIOS 里设置 RTC 定时开机。关机状态下的任务会在你下次开机后按 `StartWhenAvailable` 补跑。
- **锁屏可能让游戏不渲染**：建议把「设置 → 账户 → 登录选项 → 需要登录」设为「从不」，免得唤醒后停在锁屏、截图全黑。
- **异环必须经启动器启动**：直接跑 `HTGame.exe` 十几秒就会被踢；`LauncherTask` 负责点掉启动器上的「开始游戏」。
- **异环单实例**：阶段 3 启动前会先杀残留的 `ok-nte.exe` 和 `apps\ok-nte` 相关的 python 进程，否则新实例会被旧实例接管、不写日志。
- **日志都是 UTF-8**：`auto_daily.log` 和 `ok-script.log` 都是 UTF-8；用 PowerShell `Get-Content` 默认编码看会乱码，用 `[System.IO.File]::ReadAllLines($p, [Text.Encoding]::UTF8)`。
- **`.ps1` 里有中文必须存成带 BOM 的 UTF-8**（PowerShell 5.1 否则按 GBK 解析报语法错）。

---

## 自测

```powershell
python selftest.py
```

用无害的假阶段验证「启动进程 → 日志新增 → 命中完成标记 → 推进下一阶段 → 超时判失败 → 禁用阶段跳过 → 收尾事件」整条链路，最后打印「结论: 通过」。

---

## 许可

未指定许可证；欢迎自行修改使用。
