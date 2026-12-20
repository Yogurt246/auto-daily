#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""安装「一键日常」入口 —— 一次性动作，需要管理员。

为什么要有这个脚本
------------------
之前的一键入口是「带『以管理员身份运行』标记的快捷方式」。那会把提权交给资源管理器做，
而目标（pythonw.exe / .pyw）对系统来说是「未知发布者」，于是每次双击都会先弹一个
「打开文件 - 安全警告（发行商：未知发布者）」的确认框（用窗口探针抓到过原文）；
自己编译个 exe 能绕过它，但会撞上 Defender SmartScreen 的「Windows 已保护你的电脑」。

改成：快捷方式只调用 **微软签名的** schtasks.exe（不提权 → 不弹任何框），
由**计划任务**以最高权限把程序拉起来。计划任务这条路在这台机器上早就验证过：
每天 07:30 的那轮从来不会弹任何框。

装完之后你双击快捷方式，看到的应该只有编排器界面本身。

本脚本做的事（都在管理员权限下，可以重复跑）：
  1. 给定时任务 AutoDailyWolWake 的动作补上 --from-task（到点自动跑的那轮才关机），
     触发器原样保留；任务不存在就调 setup_schedule.ps1 重新注册；
  2. 注册两个「按需」任务（**不带任何触发器**，只能手动 /run）：
       AutoDailyNow    = 立刻自动跑一轮（--auto --manual：跑完不碰电源）
       AutoDailyManual = 只开界面，你自己点「开始执行」（--manual：跑完不碰电源）
  3. 把 4 个快捷方式（程序目录 2 个 + 桌面 2 个，沿用旧名字）重建为 →
     schtasks.exe /run /tn <任务名>（不带「以管理员身份运行」标记），
     并清掉早期版本多建的两个桌面图标；
  4. 试运行一次「只开界面」那个任务，验证弹不弹框
"""
import ctypes
import json
import os
import subprocess
import sys
from pathlib import Path

DIR = Path(__file__).resolve().parent
SCRIPT = DIR / "auto_daily.py"
CFG = DIR / "config.json"

TIMED_TASK = "AutoDailyWolWake"   # 每天定时那一个（已存在，只改动作）
NOW_TASK = "AutoDailyNow"         # 一键日常：立刻自动跑
GUI_TASK = "AutoDailyManual"      # 只开界面

FOLDER_LNKS = {
    "now": DIR / "一键日常（管理员）.lnk",
    "gui": DIR / "启动游戏日常编排器.lnk",
}


def log(msg: str = "") -> None:
    print(msg, flush=True)


def is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:  # noqa: BLE001
        return False


def elevate() -> bool:
    """用 runas 重新以管理员身份启动自己（这条提权本身可能弹一次框，只此一次）。"""
    exe = sys.executable
    rc = ctypes.windll.shell32.ShellExecuteW(
        None, "runas", exe, f'"{Path(__file__).resolve()}"', str(DIR), 1)
    return int(rc) > 32


def find_python():
    txt = DIR / "python_path.txt"
    if txt.exists():
        t = txt.read_text(encoding="utf-8", errors="replace").strip().strip('"')
        if t:
            p = Path(t)
            if p.exists():
                return p
    for c in (Path(r"F:\Tools\ok-nte\data\apps\ok-nte\python\pythonw.exe"),
              Path(r"F:\Tools\ok-nte\data\apps\ok-nte\python\python.exe")):
        if c.exists():
            return c
    import shutil
    w = shutil.which("pythonw.exe") or shutil.which("python.exe")
    return Path(w) if w else None


PS_PRELUDE = "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "


def ps(cmd: str) -> tuple[int, str]:
    """跑一段 PowerShell，返回 (rc, 输出)。路径里没有单引号，统一用单引号包字符串。

    PowerShell 往管道里写的是「控制台输出编码」的字节 —— 父进程的代码页不确定
    （cmd 里是 936、pwsh/本 harness 里是 65001），所以先强制它按 UTF-8 输出，
    我们再按 UTF-8 解码，免得中文变成乱码甚至报 UnicodeEncodeError。
    """
    p = subprocess.run(
        ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
         "-Command", PS_PRELUDE + cmd],
        capture_output=True, text=True, encoding="utf-8", errors="replace")
    return p.returncode, ((p.stdout or "") + (p.stderr or "")).strip()


def ps_ok(cmd: str) -> tuple[bool, str]:
    rc, out = ps(cmd)
    return (rc == 0 and not out.lower().startswith("不能")), out


def task_action_expr(py: Path, extra: str) -> str:
    """生成「建一个动作对象 $a」的 PowerShell 片段（$a 供后面 Register/Set 用）。"""
    arg = f'"{SCRIPT}" --config "{CFG}" {extra}'
    return (f"$a = New-ScheduledTaskAction -Execute '{py}' -Argument '{arg}' "
            f"-WorkingDirectory '{DIR}'")


PRINCIPAL = ('$p = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\\$env:USERNAME" '
             '-LogonType Interactive -RunLevel Highest')
SETTINGS = ("$s = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries "
            "-DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew")


def schedule_time() -> str:
    try:
        cfg = json.loads(CFG.read_text(encoding="utf-8"))
        t = str(cfg.get("schedule", {}).get("time") or "").strip()
        if len(t) == 5 and t[2] == ":":
            return t
    except Exception:  # noqa: BLE001
        pass
    return "07:30"


def make_shortcut(dst: Path, task: str, icon: str) -> bool:
    """用 WScript.Shell 建/改快捷方式：目标 = 微软签名的 schtasks.exe，不带提权标记。

    注意：对**已存在**的 .lnk 调 CreateShortcut() 再 Save()，会把它原有的
    「以管理员身份运行」标志位（.lnk 偏移 0x15 的 bit 0x20）留下来 —— 而那个标志位
    正是双击弹「安全警告（未知发布者）」的元凶。所以这里先删掉再新建，
    新文件必然是干净的。
    """
    try:
        if dst.exists():
            dst.unlink()
    except OSError:
        pass
    cmd = ("$w = New-Object -ComObject WScript.Shell;"
           f"$l = $w.CreateShortcut('{dst}');"
           "$l.TargetPath = 'C:\\Windows\\System32\\schtasks.exe';"
           f"$l.Arguments = '/run /tn {task}';"
           f"$l.WorkingDirectory = '{DIR}';"
           "$l.Description = '游戏日常编排器';"
           f"$l.IconLocation = '{icon}';"
           "$l.Save()")
    subprocess.run(["powershell.exe", "-NoProfile", "-Command", PS_PRELUDE + cmd],
                   capture_output=True, text=True, encoding="utf-8", errors="replace")
    return dst.exists()


def install_timed_task(py: Path) -> None:
    """定时任务：只换动作（--from-task），触发器/唤醒设置原样保留。"""
    ok, out = ps_ok(f"{task_action_expr(py, '--auto --from-task')}; "
                    f"Set-ScheduledTask -TaskName '{TIMED_TASK}' -Action $a | Out-Null; "
                    f"(Get-ScheduledTask -TaskName '{TIMED_TASK}').State")
    if ok:
        log(f"[OK] 定时任务 {TIMED_TASK} 的动作已更新（到点那轮跑完才关机/休眠）")
        return
    log(f"[..] 直接改 {TIMED_TASK} 没成功，改用 setup_schedule.ps1 重新注册…")
    at = schedule_time()
    setup = DIR / "setup_schedule.ps1"
    if setup.exists():
        p = subprocess.run(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command",
             PS_PRELUDE + f"& '{setup}' -At {at}"],
            capture_output=True, text=True, encoding="utf-8", errors="replace")
        out2 = ((p.stdout or "") + (p.stderr or "")).strip().splitlines()
        log(f"[{'OK' if p.returncode == 0 else '!!'}] setup_schedule.ps1 -At {at}"
            + (f" → {out2[-1]}" if out2 else ""))
    else:
        log(f"[!!] 找不到 {setup}，定时任务没装（手动跑不受影响）：{out.splitlines()[:1]}")


def install_ondemand_task(name: str, extra: str, desc: str, py: Path) -> str:
    """按需任务：**不带触发器** → 永远不会自己跑，只能 schtasks /run 手动触发。"""
    ok, out = ps_ok(f"{task_action_expr(py, extra)}; {PRINCIPAL}; {SETTINGS}; "
                    f"Register-ScheduledTask -TaskName '{name}' -Action $a -Principal $p "
                    f"-Settings $s -Description '{desc}' -Force | Out-Null; "
                    f"(Get-ScheduledTask -TaskName '{name}').State")
    state = out.splitlines()[-1].strip() if out else ""
    log(f"[{'OK' if ok else '!!'}] 按需任务 {name}（{desc}）{('状态=' + state) if ok else ' → ' + state}")
    return state


def main() -> int:
    try:
        sys.stdout.reconfigure(errors="replace")
    except Exception:  # noqa: BLE001
        pass

    log("=" * 66)
    log(" 安装「一键日常」入口（快捷方式 → 计划任务 → auto_daily.py）")
    log("=" * 66)

    if not is_admin():
        log("当前不是管理员，正在请求提权…")
        log("（如果这一步弹了「安全警告 / 未知发布者」，勾掉『打开此文件前总是询问』再点『打开』，")
        log("  这是最后一次看到它；装完以后双击快捷方式就不会再弹了）")
        if elevate():
            log("已把提权后的窗口弹出来，请在那边继续。这个窗口可以关掉了。")
            return 0
        log("提权失败（你点了『否』？）。请改用：右键 → 以管理员身份运行。")
        return 1

    if not SCRIPT.exists():
        log(f"找不到 {SCRIPT}")
        return 2

    py = find_python()
    if py is None:
        log("找不到 Python 解释器，无法继续。")
        return 3
    # 图标用**本项目自带**的 auto_daily.ico；绝不绑定 ok-nte/pythonw.exe 的图标 ——
    # 那些工具以后可能被你删掉，图标一删就变成白纸，跟着别人走没道理。
    ico = DIR / "auto_daily.ico"
    icon = f"{ico},0" if ico.exists() else f"{py},0"
    log(f"解释器: {py}")
    log(f"图标:   {icon}")
    log(f"配置:   {CFG}")
    log()

    # 1) 定时任务
    install_timed_task(py)

    # 2) 两个按需任务
    install_ondemand_task(NOW_TASK, "--auto --manual", "立刻自动跑一轮（跑完不碰电源）", py)
    install_ondemand_task(GUI_TASK, "--manual", "只开界面，自己点开始（跑完不碰电源）", py)

    # 3) 快捷方式：只重建**原来就有**的那 4 个名字（程序目录 2 个 + 桌面 2 个），
    #    不额外增加图标；「（管理员）」只是沿用旧名字，实际已经不再提权。
    desktop = Path(os.path.join(os.environ.get("USERPROFILE", ""), "Desktop"))
    targets = [
        (FOLDER_LNKS["now"], NOW_TASK),
        (FOLDER_LNKS["gui"], GUI_TASK),
        (desktop / "一键日常（管理员）.lnk", NOW_TASK),
        (desktop / "游戏日常编排器（管理员）.lnk", GUI_TASK),
    ]
    log()
    for dst, task in targets:
        if make_shortcut(dst, task, icon):
            log(f"[OK] 快捷方式 {dst} → schtasks /run /tn {task}")
        else:
            log(f"[!!] 快捷方式失败: {dst}")

    # 顺手清掉历史遗留的多余图标（早期版本建过不带「（管理员）」的名字）
    for extra in (desktop / "一键日常.lnk", desktop / "游戏日常编排器.lnk"):
        try:
            if extra.exists():
                extra.unlink()
                log(f"[--] 删掉多余的桌面图标 {extra.name}")
        except OSError:
            pass

    # 4) 汇总 + 试运行
    log()
    for name in (TIMED_TASK, NOW_TASK, GUI_TASK):
        rc, out = ps(f"(Get-ScheduledTask -TaskName '{name}' -ErrorAction Stop).State")
        log(f"  {name}: {out.splitlines()[-1].strip() if rc == 0 and out else '不存在'}")

    log()
    log("试运行一次「只开界面」那个任务，看看还弹不弹框…")
    rc, out = ps(f"Start-ScheduledTask -TaskName '{GUI_TASK}'")
    log(f"[{'OK' if rc == 0 else '!!'}] Start-ScheduledTask -TaskName {GUI_TASK}"
        + ("" if rc == 0 else f" → {out.splitlines()[0] if out else rc}"))
    log()
    log("说明：")
    log("  · 桌面「一键日常」/「游戏日常编排器」双击 → 走计划任务，不该再弹安全警告；")
    log("  · 手动跑的那一轮跑完只弹提示，不会关机（只有 07:30 定时那轮会关机）；")
    log("  · 如果还弹旧框，把那个框勾掉『打开此文件前总是询问』再点打开，之后就不会了；")
    log("  · 本脚本可以重复跑，幂等。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
