# -*- coding: utf-8 -*-
"""
auto_daily.py —— 三个游戏日常脚本工具的串行编排器（Windows）

流程：按顺序启动 ok-nte / OneDragon / MaaEnd，每个阶段等待「日常完成」标记出现，
      再自动结束该工具进程，进入下一阶段；全部完成后弹窗提示 + 倒计时关机。

GUI 用 tkinter（零依赖），可用 ok-nte 自带 Python 3.12 运行，也可用任何装了 tkinter 的 Python。

用法：python auto_daily.py [--config config.json] [--auto]
      --auto : 启动后 5 秒自动开始（计划任务/无人值守用）
"""
from __future__ import annotations

import argparse
import atexit
import ctypes
import dataclasses
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import traceback
from datetime import datetime
from pathlib import Path

IS_WINDOWS = os.name == "nt"
SCRIPT_DIR = Path(__file__).resolve().parent


def _force_utf8_console() -> None:
    """日志里有 ✅ ⚠️ 等字符，控制台默认 GBK 时会 UnicodeEncodeError。

    命令行走不下去就退化成替换非法字符，绝不因为打印失败而中断流程。
    """
    for name in ("stdout", "stderr"):
        stream = getattr(sys, name, None)
        if stream is None:
            continue
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass


IS_ADMIN = False
if IS_WINDOWS:
    try:
        IS_ADMIN = bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        IS_ADMIN = False

# 计划任务宿主的进程名：schtasks 到点拉起时，父进程就是它们
TASK_HOST_NAMES = {"svchost.exe", "taskeng.exe", "taskhostw.exe", "taskhost.exe"}


def _parent_process_name() -> str:
    """父进程的 exe 名（小写）。只用 ctypes，不依赖 psutil；失败返回空串。"""
    if not IS_WINDOWS:
        return ""
    try:
        from ctypes import wintypes

        class PROCESSENTRY32(ctypes.Structure):
            _fields_ = [("dwSize", wintypes.DWORD),
                        ("cntUsage", wintypes.DWORD),
                        ("th32ProcessID", wintypes.DWORD),
                        ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
                        ("th32ModuleID", wintypes.DWORD),
                        ("cntThreads", wintypes.DWORD),
                        ("th32ParentProcessID", wintypes.DWORD),
                        ("pcPriClassBase", ctypes.c_long),
                        ("dwFlags", wintypes.DWORD),
                        ("szExeFile", ctypes.c_char * 260)]

        k32 = ctypes.windll.kernel32
        snap = k32.CreateToolhelp32Snapshot(0x00000002, 0)
        if not snap or snap == ctypes.c_void_p(-1).value:
            return ""
        try:
            me, ppid = os.getpid(), 0
            e = PROCESSENTRY32()
            e.dwSize = ctypes.sizeof(PROCESSENTRY32)
            ok = k32.Process32First(snap, ctypes.byref(e))
            while ok:
                if e.th32ProcessID == me:
                    ppid = e.th32ParentProcessID
                    break
                ok = k32.Process32Next(snap, ctypes.byref(e))
            if not ppid:
                return ""
            ok = k32.Process32First(snap, ctypes.byref(e))
            while ok:
                if e.th32ProcessID == ppid:
                    return e.szExeFile.decode("mbcs", "replace").lower()
                ok = k32.Process32Next(snap, ctypes.byref(e))
        finally:
            k32.CloseHandle(snap)
    except Exception:  # noqa: BLE001
        return ""
    return ""


def called_by_task_scheduler() -> bool:
    """父进程是计划任务宿主 → 认为这一轮是计划任务到点拉起的。

    这样计划任务的动作里即使忘写 --from-task，到点那一轮也照样执行关机；
    而人双击快捷方式时父进程是启动器/资源管理器，不会被误判（自提权后父进程是那个启动器 exe）。
    """
    return _parent_process_name() in TASK_HOST_NAMES

# 界面日志同时落盘，方便无人值守（计划任务）事后查账
LOG_PATH = SCRIPT_DIR / "auto_daily.log"


def _file_log(text: str, level: str = "info") -> None:
    try:
        ts = time.strftime("%Y-%m-%d %H:%M:%S")
        body = str(text)
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            for line in (body.splitlines() or [""]):
                f.write(f"[{ts}] [{level}] {line}\n")
    except Exception:  # noqa: BLE001
        pass


# --------------------------------------------------------------------------- #
# 计划任务（每天几点跑）与配置读写
# --------------------------------------------------------------------------- #
TASK_NAME = "AutoDailyWolWake"
CREATE_NO_WINDOW = 0x08000000 if IS_WINDOWS else 0

# 菜单用：「跑完之后」→ config.json 的 on_all_done.action
DONE_ACTIONS: list[tuple[str, str]] = [
    ("none", "什么都不做"),
    ("shutdown", "关机"),
    ("hibernate", "休眠"),
    ("sleep", "睡眠"),
    ("restart", "重启"),
]
ACTION_LABELS = {k: v for k, v in DONE_ACTIONS}
LABEL_ACTIONS = {v: k for k, v in DONE_ACTIONS}


def schedule_task_info() -> dict | None:
    """查计划任务现状；不存在返回 None。返回 {'time': 'HH:MM', 'enabled': bool, 'next': str}。

    用 schtasks 而不是 PowerShell —— 快（毫秒级），界面里点开设置就要立刻看到结果。
    """
    try:
        r = subprocess.run(["schtasks", "/Query", "/TN", TASK_NAME, "/XML"],
                           capture_output=True, text=True, encoding="gbk",
                           errors="replace", creationflags=CREATE_NO_WINDOW, timeout=20)
    except Exception:  # noqa: BLE001
        return None
    if r.returncode != 0:
        return None
    xml = r.stdout or ""
    m = re.search(r"<StartBoundary>(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2})", xml)
    en = re.search(r"<Enabled>(true|false)</Enabled>", xml, re.I)
    info: dict = {
        "time": m.group(2) if m else "",
        "date": m.group(1) if m else "",
        "enabled": (en.group(1).lower() == "true") if en else True,
        "next": "",
    }
    try:
        # schtasks 的输出是 OEM 代码页（简中 = 936），按 utf-8 解码会把「下次运行时间」
        # 变成乱码、永远匹配不上；这里统一按 gbk 解（纯 ASCII 内容在 gbk 下不受影响）。
        r2 = subprocess.run(["schtasks", "/Query", "/TN", TASK_NAME, "/FO", "LIST"],
                            capture_output=True, text=True, encoding="gbk",
                            errors="replace", creationflags=CREATE_NO_WINDOW, timeout=20)
        for line in (r2.stdout or "").splitlines():
            if "下次运行时间" in line or "Next Run Time" in line:
                info["next"] = line.split(":", 1)[1].strip()
    except Exception:  # noqa: BLE001
        pass
    return info


def apply_schedule(at: str | None) -> tuple[bool, str]:
    """注册/更新计划任务（at="HH:MM"）或删除（at=None）。返回 (是否成功, 输出摘要)。

    这里**必须自己复核一遍**：`setup_schedule.ps1 -Remove` 以前用 SilentlyContinue 吞掉
    权限错误还照样打印「已删除」，结果 config 里 schedule.enabled=false、任务却还在每天
    07:30 自动跑。所以现在删完/注册完都再用 `schtasks /query` 确认一次。
    """
    ps = shutil.which("powershell") or "powershell"
    script = SCRIPT_DIR / "setup_schedule.ps1"
    if not script.is_file():
        return False, f"找不到 {script}"
    args = [ps, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)]
    args += ["-Remove"] if at is None else ["-At", at]
    try:
        r = subprocess.run(args, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", creationflags=CREATE_NO_WINDOW, timeout=180)
    except Exception as exc:  # noqa: BLE001
        return False, f"调用 PowerShell 失败: {exc}"
    out = ((r.stdout or "") + "\n" + (r.stderr or "")).strip()
    if r.returncode != 0:
        return False, out

    # 复核：任务现在到底在不在
    try:
        q = subprocess.run(["schtasks", "/query", "/tn", TASK_NAME],
                           capture_output=True, text=True, encoding="mbcs",
                           errors="replace", creationflags=CREATE_NO_WINDOW, timeout=20)
        exists = q.returncode == 0
    except Exception:  # noqa: BLE001
        exists = None
    if exists is not None:
        if at is None and exists:
            return False, ("删除计划任务失败：" + TASK_NAME +
                           " 仍然存在（多半是权限不足，请用管理员身份运行后重试）\n" + out)
        if at is not None and not exists:
            return False, ("注册计划任务失败：" + TASK_NAME +
                           " 没查到（请检查输出）\n" + out)
    return True, out


def save_config(cfg: dict, path: Path) -> None:
    """写回 config.json；先备份一份 config.json.bak（改坏了能翻回来）。"""
    try:
        if path.is_file():
            (path.parent / (path.name + ".bak")).write_bytes(path.read_bytes())
    except Exception:  # noqa: BLE001
        pass
    path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


PRESETS_PATH = SCRIPT_DIR / "stage_presets.json"


def load_stage_presets() -> list[dict]:
    """读同目录的 `stage_presets.json`（内置阶段预设，设置窗口「加回预设阶段…」用）。

    这份文件是为了解决「误删某个游戏阶段后加不回来」：GUI 里的「新增游戏…」只会给一个
    空模板，要填 cmd/日志/完成标记才能用；而预设里存的是那三个阶段真实、跑通过的配置。
    """
    try:
        data = json.loads(PRESETS_PATH.read_text(encoding="utf-8-sig"))
    except Exception:  # noqa: BLE001
        return []
    presets = data.get("presets") if isinstance(data, dict) else data
    return [p for p in (presets or []) if isinstance(p, dict) and p.get("name")]


def missing_presets(stages: list[dict]) -> list[dict]:
    """预设里有哪些阶段当前列表里没有（按 name 完全一致判断）。"""
    have = {str(s.get("name") or "").strip() for s in stages or []}
    return [dict(p) for p in load_stage_presets()
            if str(p.get("name") or "").strip() not in have]


def new_stage_template(name: str = "新游戏") -> dict:
    """新增一个游戏阶段的标准模板（默认禁用，改完再打开）。

    字段含义见 README「怎么加一个新游戏」。做成模板而不是让用户从零写 JSON，
    是因为「要填哪几个字段」才是加游戏时真正烦人的地方。
    """
    return {
        "_说明": "新增游戏：① cmd 或 path+args 改成它的启动命令（cmd 优先）；"
                 "② log_file（单个文件）或 log_dir+log_glob（按日期轮转的目录）；"
                 "③ success_patterns 填「日常跑完」的正则；④ 改完把 enabled 设成 true。",
        "name": name,
        "enabled": False,
        "description": "",
        "cmd": [],
        "path": "",
        "args": [],
        "cwd": "",
        "env": {},
        "pre_launch": {"cmd": [], "cwd": "", "if_not_running": "", "wait_sec": 0},
        "log_file": "",
        "log_dir": "",
        "log_glob": "",
        "success_patterns": [],
        "failure_patterns": [],
        "require_window": {"class_contains": "", "title_contains": "", "hint": "",
                           "timeout_sec": 1800, "poll_sec": 3, "proceed_after_sec": 0},
        "manual_start": {"enabled": False, "hint": "", "prompt_after_sec": 0},
        "timeout_sec": 7200,
        "idle_timeout_sec": 0,
        "poll_sec": 3,
        "settle_sec": 60,
        "settle_min_sec": 15,
        "settle_max_sec": 180,
        "pause_on_failure": False,
        "kill_owned_process": True,
        "close_processes": [],
        "close_extra_processes": [],
        "close_wait_sec": 5,
        "close_on_failure": True,
    }


# --------------------------------------------------------------------------- #
# 单实例锁
# --------------------------------------------------------------------------- #
# 为什么必须有：这是一条会「自动关机」的无人值守流水线。如果同时跑两份，
# 两个实例会各自去驱动 OneDragon/ ok-nte（抢同一个游戏窗口），最后各自排一个
# 关机倒计时。计划任务到点触发时，用户手上那份界面程序很可能还开着。
LOCK_PATH = SCRIPT_DIR / "auto_daily.lock"
_LOCK_OWNED = False


def _pid_alive(pid: int) -> bool:
    """进程是否还活着。不能用 os.kill(pid, 0)：Windows 上它等价于 TerminateProcess。"""
    if not IS_WINDOWS or pid <= 0:
        return False
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    STILL_ACTIVE = 259
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return False
    try:
        code = ctypes.c_ulong()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return False
        return code.value == STILL_ACTIVE
    finally:
        kernel32.CloseHandle(handle)


def acquire_single_instance() -> tuple[bool, str]:
    """拿到锁返回 (True, "")；已有活着的实例在跑返回 (False, 说明)。"""
    global _LOCK_OWNED
    holder = ""
    try:
        if LOCK_PATH.is_file():
            # utf-8-sig：万一锁文件被记事本/Set-Content 写成了带 BOM，BOM 会让 int() 抛异常，
            # 而我们一旦把「解析失败」当成「锁是过期的」，就会在别人正在跑的时候抢进来。
            raw = LOCK_PATH.read_text(encoding="utf-8-sig", errors="ignore").strip()
            old = int(raw.split()[0]) if raw.split() else 0
            if old and old != os.getpid() and _pid_alive(old):
                return False, f"另一个实例正在运行（PID={old}）"
            holder = raw
    except Exception:  # noqa: BLE001
        holder = ""
    try:
        LOCK_PATH.write_text(f"{os.getpid()} {time.strftime('%Y-%m-%d %H:%M:%S')}\n",
                             encoding="utf-8")
        _LOCK_OWNED = True
    except Exception:  # noqa: BLE001
        pass          # 写不了锁文件（权限/只读盘）不该阻断运行
    if holder:
        _file_log(f"发现过期锁文件（{holder}），已覆盖。", "warn")
    return True, ""


def release_single_instance() -> None:
    if not _LOCK_OWNED:
        return
    try:
        raw = LOCK_PATH.read_text(encoding="utf-8-sig", errors="ignore").strip()
        if raw.split() and int(raw.split()[0]) == os.getpid():
            LOCK_PATH.unlink()
    except Exception:  # noqa: BLE001
        pass


# --------------------------------------------------------------------------- #
# 事件 & 日志
# --------------------------------------------------------------------------- #
@dataclasses.dataclass
class Ev:
    kind: str          # log | stage | state | done | confirm
    text: str = ""
    level: str = "info"
    stage: int = -1
    status: str = ""
    detail: str = ""
    success: bool = True


def now_str() -> str:
    return datetime.now().strftime("%H:%M:%S")


def strip_ansi(s: str) -> str:
    return re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", s)


def first_line(s: str, limit: int = 200) -> str:
    s = strip_ansi(s or "").strip().replace("\r", "")
    line = s.split("\n", 1)[0].strip()
    return line[:limit]


# --------------------------------------------------------------------------- #
# 进程 / 窗口 / 电源 工具
# --------------------------------------------------------------------------- #
def _run_capture(args: list[str], timeout: int = 15,
                 env: dict | None = None) -> tuple[int, str]:
    """跑一个控制台命令并返回 (返回码, 输出)。用二进制读再解码，避免 GBK/UTF-8 混用出错。

    超时必须连子孙进程一起杀：`git ls-remote` 会再起 `git-remote-https.exe`，只杀直接
    子进程的话孙进程仍握着 stdout 管道，communicate() 会一直等管道关闭 —— 实测版本检查
    在这里挂死过 3 分多钟，整条自动化链卡在第一步。超时统一返回 124（照抄 timeout 命令）。
    """
    flags = 0x08000000 if IS_WINDOWS else 0
    try:
        proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                env=env, creationflags=flags)
    except Exception:
        return -1, ""
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                           capture_output=True, timeout=10, creationflags=flags)
        except Exception:
            pass
        try:
            proc.communicate(timeout=5)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        return 124, ""
    raw = (out or b"") + (err or b"")
    text = raw.decode("utf-8", errors="replace")
    if "\ufffd" in text:
        text = raw.decode("mbcs", errors="replace")
    return proc.returncode, text


def _proc_name_via_api(pid: int) -> str:
    """用 OpenProcess+QueryFullProcessImageNameW 取进程名（不依赖 tasklist 权限）。"""
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    kernel32 = ctypes.windll.kernel32
    kernel32.OpenProcess.restype = ctypes.c_void_p
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = ctypes.c_uint(1024)
        if kernel32.QueryFullProcessImageNameW(ctypes.c_void_p(handle), 0, buf,
                                               ctypes.byref(size)):
            return os.path.basename(buf.value)
    except Exception:
        pass
    finally:
        kernel32.CloseHandle(ctypes.c_void_p(handle))
    return ""


def _enum_pids() -> list[int]:
    """用 CreateToolhelp32Snapshot 枚举进程（比 tasklist 权限要求低）。"""
    TH32CS_SNAPPROCESS = 0x00000002
    INVALID = ctypes.c_void_p(-1).value
    kernel32 = ctypes.windll.kernel32

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", ctypes.c_ulong),
            ("cntUsage", ctypes.c_ulong),
            ("th32ProcessID", ctypes.c_ulong),
            ("th32DefaultHeapID", ctypes.c_void_p),
            ("th32ModuleID", ctypes.c_ulong),
            ("cntThreads", ctypes.c_ulong),
            ("th32ParentProcessID", ctypes.c_ulong),
            ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", ctypes.c_ulong),
            ("szExeFile", ctypes.c_wchar * 260),
        ]

    kernel32.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
    kernel32.Process32FirstW.argtypes = [ctypes.c_void_p, ctypes.POINTER(PROCESSENTRY32W)]
    kernel32.Process32NextW.argtypes = [ctypes.c_void_p, ctypes.POINTER(PROCESSENTRY32W)]

    snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not snap or snap == INVALID:
        return []
    pids: list[int] = []
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        ok = kernel32.Process32FirstW(ctypes.c_void_p(snap), ctypes.byref(entry))
        while ok:
            pids.append(int(entry.th32ProcessID))
            entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
            ok = kernel32.Process32NextW(ctypes.c_void_p(snap), ctypes.byref(entry))
    finally:
        kernel32.CloseHandle(ctypes.c_void_p(snap))
    return pids


def find_pids(name: str) -> list[int]:
    if not name or not IS_WINDOWS:
        return []
    target = name.lower()
    pids = [pid for pid in _enum_pids() if _proc_name_via_api(pid).lower() == target]
    if pids:
        return pids
    # 退路：tasklist（某些环境里它权限更宽松；也可能因沙箱被拒）
    rc, out = _run_capture(["tasklist", "/FI", f"IMAGENAME eq {name}", "/NH", "/FO", "CSV"])
    if rc == 0:
        for line in out.splitlines():
            if target in line.lower():
                parts = [p.strip().strip('"') for p in line.split('","')]
                for p in parts:
                    if p.isdigit():
                        pids.append(int(p))
                        break
    return pids


def process_running(name: str) -> bool:
    return bool(find_pids(name))


def kill_process(name: str) -> None:
    """按进程名强制结束（含子进程）。API 失败时退路是 taskkill。"""
    if not name or not IS_WINDOWS:
        return
    PROCESS_TERMINATE = 0x0001
    kernel32 = ctypes.windll.kernel32
    for pid in find_pids(name):
        try:
            kernel32.OpenProcess.restype = ctypes.c_void_p
            handle = kernel32.OpenProcess(PROCESS_TERMINATE, False, pid)
            if handle:
                kernel32.TerminateProcess(ctypes.c_void_p(handle), 1)
                kernel32.CloseHandle(ctypes.c_void_p(handle))
        except Exception:
            pass
    _run_capture(["taskkill", "/F", "/T", "/IM", name], timeout=30)


def kill_matching_processes(names: list[str],
                            cmdline_contains: list[str] | None = None,
                            cmdline_images: list[str] | None = None) -> list[str]:
    """按「进程名」+「命令行包含某段」结束进程，返回被结束的 `名字(PID)` 列表。

    为什么不能只用进程名：ok-nte 的界面进程叫 `pythonw.exe`/`python.exe`，跟编排器自己
    同名，按名字杀会把编排器一起杀掉。所以要靠命令行里有没有
    `apps\\ok-nte\\working` 这种特征来认。

    为什么命令行规则还要限定镜像名：光看「谁的命令行里出现这段字」会连 powershell、
    甚至调用它的外壳一起算进去（实测差点把整个外壳杀掉）。所以默认只认 python 系进程。
    """
    names = [str(n) for n in (names or []) if str(n).strip()]
    contains = [str(c) for c in (cmdline_contains or []) if str(c).strip()]
    images = [str(n) for n in (cmdline_images or ["python.exe", "pythonw.exe"])
              if str(n).strip()]
    if not names and not contains:
        return []

    def _quote(items: list[str]) -> str:
        return ",".join("'" + i.replace("'", "''") + "'" for i in items)

    conds = []
    if names:
        conds.append(f"($_.Name -in @({_quote(names)}))")
    if contains:
        # 注意 PowerShell 的 -like 通配符是 * 而不是 %：写 % 会变成「字面量取字」，永远不匹配
        likes = " -or ".join(f"($_.CommandLine -like '*{c}*')" for c in contains)
        conds.append(f"(($_.Name -in @({_quote(images)})) -and ($_.CommandLine) -and ({likes}))")
    script = (
        "$ErrorActionPreference='SilentlyContinue'; "
        "Get-CimInstance Win32_Process | Where-Object { " + " -or ".join(conds) + " } | "
        "ForEach-Object { $n=$_.Name; $i=$_.ProcessId; "
        "Stop-Process -Id $i -Force -ErrorAction SilentlyContinue; \"$n($i)\" }"
    )
    rc, out = _run_capture(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                            "[Console]::OutputEncoding=[Text.Encoding]::UTF8; " + script],
                           timeout=60)
    killed = [ln.strip() for ln in (out or "").splitlines() if ln.strip()]
    if rc != 0 and not killed:
        return []
    return killed


def list_windows() -> list[tuple[int, str, str]]:
    """返回 [(hwnd, 类名, 标题), ...]，仅可见窗口。"""
    if not IS_WINDOWS:
        return []
    result: list[tuple[int, str, str]] = []
    user32 = ctypes.windll.user32

    @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    def _cb(hwnd, _lparam):
        try:
            if not user32.IsWindowVisible(hwnd):
                return True
            ln = user32.GetWindowTextLengthW(hwnd)
            buf = ctypes.create_unicode_buffer(ln + 1)
            user32.GetWindowTextW(hwnd, buf, ln + 1)
            cbuf = ctypes.create_unicode_buffer(256)
            user32.GetClassNameW(hwnd, cbuf, 256)
            result.append((int(hwnd), cbuf.value, buf.value))
        except Exception:
            pass
        return True

    try:
        user32.EnumWindows(_cb, 0)
    except Exception:
        pass
    return result


def window_found(cls_sub: str, title_sub: str) -> bool:
    for _hwnd, cls, title in list_windows():
        if cls_sub and cls_sub.lower() in cls.lower():
            return True
        if title_sub and title_sub.lower() in title.lower():
            return True
    return False


_ES_CONTINUOUS = 0x80000000
_ES_SYSTEM_REQUIRED = 0x00000001


def keep_awake(on: bool) -> None:
    if not IS_WINDOWS:
        return
    try:
        flags = _ES_CONTINUOUS | (_ES_SYSTEM_REQUIRED if on else 0)
        ctypes.windll.kernel32.SetThreadExecutionState(ctypes.c_uint(flags))
    except Exception:
        pass


def shutdown_now(action: str) -> str:
    """action: shutdown | restart | hibernate | sleep"""
    if not IS_WINDOWS:
        return "非 Windows，跳过电源操作"
    args = {
        "shutdown": ["shutdown", "/s", "/t", "0"],
        "restart": ["shutdown", "/r", "/t", "0"],
        "hibernate": ["shutdown", "/h"],
        "sleep": ["rundll32.exe", "powrprof.dll,SetSuspendState", "0,1,0"],
    }.get(action)
    if not args:
        return f"未知电源动作: {action}"
    try:
        subprocess.Popen(args, creationflags=0x08000000)
        return f"已发送 {action} 指令"
    except Exception as exc:  # noqa: BLE001
        return f"{action} 失败: {exc}"


def abort_shutdown() -> str:
    if not IS_WINDOWS:
        return ""
    rc, out = _run_capture(["shutdown", "/a"], timeout=10)
    return out.strip() or ("已取消系统关机" if rc == 0 else "没有待取消的关机")


def schedule_shutdown(seconds: int) -> str:
    if not IS_WINDOWS:
        return ""
    subprocess.Popen(["shutdown", "/s", "/t", str(max(1, int(seconds)))],
                     creationflags=0x08000000)
    return f"系统将在 {seconds} 秒后关机（可在本界面点『取消关机』）"


# --------------------------------------------------------------------------- #
# 阶段配置
# --------------------------------------------------------------------------- #
class Series:
    """找日志文件里的新内容：启动时记录各文件当前位置，之后只看新增行。"""

    def __init__(self, notifier=None):
        self.offsets: dict[str, int] = {}
        self.context: dict[str, str] = {}   # 控制台直跑时的滚动缓冲
        self.notifier = notifier             # 可选：Series 内部的提示往编排器日志里送

    def log_note(self, text: str) -> None:
        if self.notifier is not None:
            try:
                self.notifier(text, "info")
            except Exception:
                pass

    def find_logfile(self, stage: dict) -> Path | None:
        explicit = stage.get("log_file") or ""
        if explicit:
            p = Path(explicit)
            if p.is_file():
                return p
        pattern = stage.get("log_glob") or ""
        base = Path(stage.get("log_dir") or ".")
        if pattern:
            try:
                cands = [p for p in base.glob(pattern) if p.is_file()]
            except Exception:
                cands = []
            if cands:
                return max(cands, key=lambda p: p.stat().st_mtime)
        return None

    def snapshot(self, stage: dict) -> Path | None:
        p = self.find_logfile(stage)
        if p is None:
            return None
        try:
            self.offsets[str(p)] = p.stat().st_size
        except Exception:
            self.offsets[str(p)] = 0
        return p

    def read_new(self, p: Path) -> str:
        key = str(p)
        try:
            size = p.stat().st_size
        except Exception:
            return ""
        offset = self.offsets.get(key)
        if offset is None:
            offset = 0
        if size < offset:          # 文件被截断/轮转
            offset = 0
        if size == offset:
            # 阶段配置里给了 log_file 时仍需能看到整个文件末尾的内容：
            return ""
        try:
            with open(p, "rb") as fh:
                fh.seek(offset)
                raw = fh.read()
            self.offsets[key] = offset + len(raw)
        except Exception:
            return ""
        for enc in ("utf-8", "utf-8-sig", "gbk"):
            try:
                return raw.decode(enc, errors="replace")
            except Exception:
                continue
        return raw.decode("utf-8", errors="replace")

    def _sync_target(self, stage: dict, p: Path) -> Path:
        """跟随日志轮转：若目录+通配符指向了更"新"的文件，切过去。

        MaaEnd 的日志是按日期命名的（`debug\\2026-10-13-1.log`），跨零点跑或工具
        自己新建文件时必须能跟过去，否则会一直读旧文件、永远等不到完成标记。
        """
        if not (stage.get("log_glob") and not stage.get("log_file")):
            return p
        fresh = self.find_logfile(stage)
        if fresh is None or str(fresh) == str(p):
            return p
        try:
            if fresh.stat().st_mtime > p.stat().st_mtime + 0.5:
                self.log_note(f"日志文件已轮转，改监测: {fresh.name}")
                self.offsets.setdefault(str(fresh), 0)
                return fresh
        except Exception:
            pass
        return p

    def scan(self, stage: dict, hooks: dict) -> tuple[str, str, str]:
        """返回 (状态, 命中行, 说明)。状态 in {'wait','ok','fail'}"""
        p = self.find_logfile(stage)
        if p is None:
            return "wait", "", ""
        p = self._sync_target(stage, p)

        ok_pat = [re.compile(x, re.I) for x in (stage.get("success_patterns") or [])]
        bad_pat = [re.compile(x, re.I) for x in (stage.get("failure_patterns") or [])]

        # 控制台直跑模式：直接看文件末尾缓冲
        tail_mode = bool(stage.get("log_tail_mode"))
        if tail_mode:
            try:
                text = p.read_text(encoding="utf-8", errors="replace")[-8000:]
            except Exception:
                return "wait", "", ""
            lines = [l for l in text.splitlines() if l.strip()]
            for line in reversed(lines[-60:]):
                for r in ok_pat:
                    if r.search(line):
                        return "ok", line, ""
            return "wait", "", ""

        text = self.read_new(p)
        if not text:
            return "wait", "", ""
        lines = [l for l in text.splitlines() if l.strip()]
        hay = "\n".join(lines)
        for line in lines:
            for r in ok_pat:
                if r.search(line):
                    # 整段（含报告多行）里若有失败模式，判失败
                    for rb in bad_pat:
                        if rb.search(hay):
                            return "fail", line, f"命中失败特征: {rb.pattern}"
                    return "ok", line, ""
        for line in lines:
            for rb in bad_pat:
                if rb.search(line):
                    return "fail", line, f"命中失败特征: {rb.pattern}"
        return "wait", "", ""


# --------------------------------------------------------------------------- #
# 更新流程：三个工具各自「真正升级」怎么做
# --------------------------------------------------------------------------- #
# 2026-10-21 的教训：ok-nte 在跑的时候赶上它自己自动更新（v1.4.15 → v1.4.16），
# 更新期间它一行日志都不写，第三阶段被「日志 30 分钟没动」判成停滞、直接失败。
# 所以更新必须在三个阶段之前主动做完，而不是等工具自己撞上。
UPDATE_DEFAULTS: dict = {
    "enabled": True,              # 跑之前先查更新
    "apply": False,               # 默认只检查不安装（先升后启会出事，理由见 apply_updates）
    "total_timeout_sec": 1800,    # 整个更新阶段最多花多久（超了就边跑边更）
    "http_proxy": "",
    "oknte": {
        "enabled": True,
        "exe": r"F:\Tools\ok-nte\ok-nte.exe",
        "app_json": r"F:\Tools\ok-nte\data\apps\ok-nte\app.json",
        "repo": r"F:\Tools\ok-nte\data\apps\ok-nte\repo",
        "git_url": "https://cnb.cool/BnanZ0/ok-nte-update.git",
        "git_timeout_sec": 120,
        "number_versions": 3,     # 问最近的几个版本，用来看「最新」是哪个
        "release_only": True,     # 不装预览版
        "api_timeout_sec": 120,
        "update_timeout_sec": 900,
    },
    "onedragon": {
        "enabled": True,
        "path": r"F:\Tools\ZenlessZoneZero-OneDragon-v2.4.6-Full-Environment",
        "remote": "origin",
        "branch": "main",
        "git_timeout_sec": 600,
    },
    "maaend": {
        "enabled": True,
        "check_only": True,       # 整包解压会覆盖 MXU 目录，先只报版本不自动装
        "path": r"F:\Tools\MaaEnd-win-x86_64-v2.11.0",
        "repo": "MaaXYZ/MaaEnd",
    },
}


def update_settings(cfg: dict) -> dict:
    """把 config.json 里的 updates 段与默认值合并（兼容老的 update_check 段）。"""
    def _copy(v):
        return {k: _copy(x) for k, x in v.items()} if isinstance(v, dict) else v

    out = {k: _copy(v) for k, v in UPDATE_DEFAULTS.items()}
    legacy = cfg.get("update_check") or {}
    user = cfg.get("updates") or {}
    if "enabled" not in user and "enabled" in legacy:
        out["enabled"] = bool(legacy.get("enabled", True))
    if "http_proxy" not in user and legacy.get("http_proxy"):
        out["http_proxy"] = str(legacy["http_proxy"])
    for key, val in user.items():
        if isinstance(val, dict) and isinstance(out.get(key), dict):
            out[key].update(val)
        else:
            out[key] = val
    return out


def _ver_tuple(v):
    """v1.4.16 / 1.4 / 2.11.0 → 可比较的元组。"""
    if not v:
        return None
    m = re.match(r"^[vV]?(\d+)(?:\.(\d+))?(?:\.(\d+))?", str(v).strip())
    if not m:
        return None
    return tuple(int(x or 0) for x in m.groups())


def _git_env() -> dict:
    """git 必须完全非交互，否则网络不通时会卡在等输入。"""
    env = dict(os.environ)
    env.update({
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_ASKPASS": "echo",
        "GCM_INTERACTIVE": "never",
        "GIT_HTTP_LOW_SPEED_LIMIT": "1000",
        "GIT_HTTP_LOW_SPEED_TIME": "10",
    })
    return env


def _read_json_file(path) -> dict:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8", errors="replace"))
    except Exception:  # noqa: BLE001
        return {}


def _http_json(url: str, timeout: float = 5.0) -> dict | None:
    import urllib.request

    req = urllib.request.Request(
        url, headers={"User-Agent": "auto_daily-update",
                      "Accept": "application/vnd.github+json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as fh:
            return json.loads(fh.read().decode("utf-8", errors="replace"))
    except Exception:  # noqa: BLE001
        return None


def oknte_launcher_api(exe: str, args: list[str],
                       timeout: float = 120.0) -> tuple[object, str]:
    """调 ok-nte.exe 的命令行接口，返回 (结果, 出错说明)。

    这个启动器不往 stdout 打印：参数末尾加 `--response-file <路径>`，它干完把 JSON
    写进那个文件（ok-nte 自带的 pyappify/__init__.py 就是这么调的）。
    """
    import tempfile
    import uuid

    resp = os.path.join(tempfile.gettempdir(),
                        f"pyappify-response-{os.getpid()}-{uuid.uuid4().hex}.json")
    try:
        proc = subprocess.Popen([exe, *args, "--response-file", resp],
                                cwd=os.path.dirname(exe) or None,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                creationflags=0x08000000 if IS_WINDOWS else 0)
    except Exception as exc:  # noqa: BLE001
        return None, f"启动器拉不起来：{exc}"

    deadline = time.time() + max(5.0, float(timeout))
    data, err = None, ""
    try:
        while time.time() < deadline:
            if os.path.exists(resp):
                try:
                    data = json.loads(Path(resp).read_text(encoding="utf-8",
                                                           errors="replace"))
                    break
                except Exception:  # noqa: BLE001
                    data = None            # 可能还没写完，下一轮再看
            if proc.poll() is not None and not os.path.exists(resp):
                time.sleep(0.3)            # 给它一点时间落盘
                if not os.path.exists(resp):
                    err = f"启动器退出（返回码 {proc.returncode}）但没有返回结果"
                    break
            time.sleep(0.2)
        else:
            err = f"等了 {float(timeout):.0f} 秒还没有结果"
    finally:
        if data is None and proc.poll() is None:
            try:
                proc.terminate()
            except Exception:  # noqa: BLE001
                pass
        try:
            os.remove(resp)
        except OSError:
            pass
    if isinstance(data, dict) and data.get("error"):
        return None, str(data["error"])
    return data, err


def oknte_remote_tags(nte: dict, limit: int = 3) -> tuple[list[str], str]:
    """只读地问 git 要 ok-nte 最新的几个 tag（最新在前）。

    为什么优先用 git 而不是启动器：实测调 `ok-nte.exe --get-version-list` 会有副作用 ——
    pyappify 外壳可能顺手把自己 AUTO_UPDATE 了、甚至把界面拉起来。2026-10-24 那轮就是
    一开跑就冒出 ok-nte 窗口，然后真到跑日常时又因为「已经有实例在跑」什么都不干。
    读 git tag 完全是只读操作，不碰启动器。
    """
    repo = str(nte.get("repo") or r"F:\Tools\ok-nte\data\apps\ok-nte\repo")
    url = str(nte.get("git_url") or "https://cnb.cool/BnanZ0/ok-nte-update.git")
    if not (Path(repo) / ".git").exists():
        return [], f"不是 git 仓库：{repo}"
    rc, out = _run_capture(["git", "-C", repo, "ls-remote", "--tags", "--refs", url],
                           int(nte.get("git_timeout_sec") or 120), env=_git_env())
    if rc != 0:
        first = [l.strip() for l in (out or "").splitlines() if l.strip()][:1]
        return [], (first[0][:160] if first else f"git 返回 {rc}")
    names = []
    for line in (out or "").splitlines():
        parts = line.split()
        if len(parts) >= 2 and _ver_tuple(parts[1].rsplit("/", 1)[-1]):
            names.append(parts[1].rsplit("/", 1)[-1])
    if nte.get("release_only", True):
        names = [n for n in names if "-" not in n]      # 排除预览版
    names.sort(key=lambda v: _ver_tuple(v), reverse=True)
    return names[:limit], ""


def oknte_version_list(nte: dict) -> tuple[list[str], str]:
    """拿最近的版本号（最新在前）：先用 git tag（只读），不行再问启动器。"""
    tags, err = oknte_remote_tags(nte, int(nte.get("number_versions") or 3))
    if tags:
        return tags, ""
    exe = str(nte.get("exe") or "")
    if not exe:
        return [], err or "配置里没有 oknte.exe 路径"
    args = ["--get-version-list",
            "--number-versions", str(int(nte.get("number_versions") or 3)),
            "--release-only", "true" if nte.get("release_only", True) else "false"]
    data, err2 = oknte_launcher_api(exe, args,
                                    timeout=float(nte.get("api_timeout_sec") or 120))
    if not isinstance(data, list):
        return [], err2 or err or "启动器没有返回版本列表"
    versions = []
    for item in data:
        ver = str((item or {}).get("version") or "") if isinstance(item, dict) else ""
        if ver:
            versions.append(ver)
    return versions, ""


def apply_oknte_update(nte: dict, log) -> bool:
    """把 ok-nte 升到最新版（走它自己的启动器接口，不用点界面）。"""
    app_json = Path(str(nte.get("app_json") or ""))
    meta = _read_json_file(app_json)
    cur = str(meta.get("current_version") or "")
    versions, err = oknte_version_list(nte)
    latest = versions[0] if versions else ""
    if not latest:
        log(f"ok-nte 版本检查失败：{err or '拿不到版本列表'}", "warn")
        return False
    ct, lt = _ver_tuple(cur), _ver_tuple(latest)
    if ct and lt and lt <= ct:
        log(f"ok-nte 已是最新（{cur}）")
        return True
    log(f"ok-nte 要升级：{cur or '未知'} → {latest}"
        f"（升级期间别动游戏窗口，通常 1～3 分钟）…", "warn")
    t0 = time.time()
    res, err = None, ""
    try:
        res, err = oknte_launcher_api(str(nte.get("exe") or ""),
                                      ["--update-to-version", latest],
                                      timeout=float(nte.get("update_timeout_sec") or 900))
    finally:
        # 不管成功还是超时，都要把启动器顺手拉起来的界面实例清掉：
        # 它会赖着不走，等到阶段 3 真要跑日常时新实例就被它接管（既不跑任务也不写日志）。
        killed = kill_matching_processes(["ok-nte.exe"], [r"apps\ok-nte\working"])
        if killed:
            log("升级后清掉了启动器顺带拉起的实例: " + ", ".join(killed))
    after = str(_read_json_file(app_json).get("current_version") or "")
    at = _ver_tuple(after)
    done = bool(isinstance(res, dict) and res.get("updated")) or bool(at and lt and at >= lt)
    if done:
        log(f"ok-nte 升级完成：{cur or '?'} → {after or latest}"
            f"（耗时 {time.time() - t0:.0f} 秒）", "ok")
        return True
    log(f"ok-nte 升级失败：{err or '启动器没有确认更新完成'}"
        f"（当前仍是 {after or cur or '未知'}；可手动双击 ok-nte.exe 让它自己升）", "error")
    return False


def _parse_ls_remote(text: str) -> tuple[str, str]:
    """从 `git ls-remote` 的输出里取出提交哈希；取不到时返回错误说明。

    实测网络/凭据出问题时这条命令的 stdout+stderr 会混进 `fatal: ...`，
    如果直接把第一段当哈希，就会得出「远端版本是 fatal:」这种荒唐结论。
    """
    for line in str(text or "").splitlines():
        parts = line.split()
        if parts and re.fullmatch(r"[0-9a-fA-F]{40}", parts[0]):
            return parts[0].lower(), ""
    first = [l.strip() for l in str(text or "").splitlines() if l.strip()][:1]
    return "", (first[0][:200] if first else "没有任何输出")


def apply_onedragon_update(od: dict, log) -> bool:
    """OneDragon 是 git 仓库：远端 main 变了就 git pull --ff-only。"""
    path = str(od.get("path") or "")
    if not (Path(path) / ".git").exists():
        log(f"OneDragon 目录不是 git 仓库，跳过升级：{path}", "warn")
        return False
    env = _git_env()
    remote = str(od.get("remote") or "origin")
    branch = str(od.get("branch") or "main")
    _, out = _run_capture(["git", "-C", path, "rev-parse", "HEAD"], 30, env=env)
    local = out.strip()
    _, out2 = _run_capture(["git", "-C", path, "ls-remote", remote, f"refs/heads/{branch}"],
                           60, env=env)
    remote_hash, why = _parse_ls_remote(out2)
    if not remote_hash:
        log(f"OneDragon 远端版本拿不到（{why}），跳过升级", "warn")
        return False
    if local[:7] and remote_hash.startswith(local[:7]):
        log(f"OneDragon 已是最新（{local[:7]}）")
        return True
    log(f"OneDragon 要升级：{local[:7] or '未知'} → {remote_hash[:7]}，执行 git pull --ff-only …",
        "warn")
    rc, out3 = _run_capture(["git", "-C", path, "pull", "--ff-only", remote, branch],
                            int(od.get("git_timeout_sec") or 600), env=env)
    for line in [l for l in out3.strip().splitlines() if l.strip()][-6:]:
        log("  " + line)
    _, out4 = _run_capture(["git", "-C", path, "rev-parse", "HEAD"], 30, env=env)
    new = out4.strip()
    if new[:7] and remote_hash.startswith(new[:7]):
        log(f"OneDragon 升级完成：{local[:7]} → {new[:7]}", "ok")
        return True
    log(f"OneDragon 升级没成功（git 返回 {rc}）：多半是本地有改动或当前不在干净状态，"
        f"可以在 OneDragon 启动器里点『更新』。", "error")
    return False


def report_maaend_update(mx: dict, log) -> None:
    """MaaEnd 只报版本（整包替换会覆盖 MXU 配置，不自动装）。"""
    cur = str(_read_json_file(Path(str(mx.get("path") or "")) / "interface.json")
              .get("version") or "")
    rel = _http_json(f"https://api.github.com/repos/{mx.get('repo') or 'MaaXYZ/MaaEnd'}"
                     f"/releases/latest")
    if not rel:
        log("MaaEnd 版本检查失败（无网络或 GitHub 不可达）", "warn")
        return
    tag = str(rel.get("tag_name") or "")
    ct, rt = _ver_tuple(cur), _ver_tuple(tag)
    if ct and rt and rt > ct:
        log(f"MaaEnd(MXU) 有新版本：{cur} → {tag}"
            f"（整包替换，需要手动装：{rel.get('html_url') or '见 GitHub Releases'}）", "warn")
    elif cur:
        log(f"MaaEnd(MXU) 已是最新（{cur}）")
    else:
        log(f"MaaEnd(MXU) 本地版本读不到（找不到 interface.json，路径={mx.get('path')}），"
            f"远端最新是 {tag or '未知'}；只报告，不自动装", "warn")


def report_oknte_version(nte: dict, log) -> None:
    """只报 ok-nte 版本（只读 git tag，不碰启动器 → 不会弹界面、不触发它自动更新）。"""
    cur = str(_read_json_file(nte.get("app_json") or "").get("current_version") or "")
    tags, err = oknte_remote_tags(nte, int(nte.get("number_versions") or 3))
    latest = tags[0] if tags else ""
    ct, lt = _ver_tuple(cur), _ver_tuple(latest)
    if not latest:
        log(f"ok-nte 版本检查失败（{err or '拿不到版本列表'}）", "warn")
    elif ct and lt and lt > ct:
        log(f"ok-nte 有新版本：{cur} → {latest}"
            f"（它自己下次启动会更新；想现在装就跑 --update-only）", "warn")
    else:
        log(f"ok-nte 已是最新（{cur or '未知'}）")


def report_onedragon_version(od: dict, log) -> None:
    """只报 OneDragon 版本（不做 git pull，原因见 apply_updates 的说明）。"""
    path = str(od.get("path") or "")
    if not (Path(path) / ".git").exists():
        log(f"OneDragon 目录不是 git 仓库，跳过：{path}", "warn")
        return
    env = _git_env()
    remote = str(od.get("remote") or "origin")
    branch = str(od.get("branch") or "main")
    _, out = _run_capture(["git", "-C", path, "rev-parse", "--short", "HEAD"], 30, env=env)
    local = out.strip()
    _, out2 = _run_capture(["git", "-C", path, "ls-remote", remote, f"refs/heads/{branch}"],
                           60, env=env)
    rhash, why = _parse_ls_remote(out2)
    if not rhash:
        log(f"OneDragon 版本检查失败（{why[:80]}），跳过", "warn")
        return
    if local and rhash.startswith(local[:7]):
        log(f"OneDragon 已是最新（{local[:7]}）")
    else:
        log(f"OneDragon 有新版本：{local[:7] or '未知'} → {rhash[:7]}"
            f"（它自己的启动器每次启动都会 git fetch 自更新，不用我们 pull）", "warn")


def apply_updates(cfg: dict, log, force: bool = False) -> bool:
    """开跑前的更新处理。返回是否全部顺利。

    **默认只检查、不安装**（`updates.apply: false`），因为实测「先升级再启动」会出事：

    - OneDragon：它的启动器（`python_launcher_framework`）每次启动都会自己 `git fetch`
      并切分支。我们刚 `git pull` 完就立刻拉起它，代码正好是「刚被外部改过」的状态，
      实测会 **3 秒内 exit code=1 直接退出**（2026-10-24、10-25、10-26 三轮全这样；
      10-23 之前没 pull 的时候一直正常）。
    - ok-nte：用启动器接口 `--update-to-version` 升级时会把**界面实例一起拉起来**，那个实例
      赖着不走，等阶段 3 真要跑日常时新实例就被它接管 —— 既不跑任务也不写日志
      （2026-10-24~26 那几次「一打开就冒 ok-nte、异环没跑」都是这个）。

    两个工具本来就会在启动时自更新，所以平时只检查+报告就够了。真要手动装一遍，用
    `python auto_daily.py --update-only`（force=True，并且装完会把残留实例清掉）。
    """
    upd = update_settings(cfg)
    proxy = str(upd.get("http_proxy") or "").strip()
    if proxy:
        os.environ.setdefault("HTTP_PROXY", proxy)
        os.environ.setdefault("HTTPS_PROXY", proxy)

    all_ok = True
    nte = upd.get("oknte") or {}
    if nte.get("enabled", True):
        try:
            if force or nte.get("apply", upd.get("apply", True)):
                all_ok = apply_oknte_update(nte, log) and all_ok
            else:
                report_oknte_version(nte, log)
        except Exception as exc:  # noqa: BLE001
            log(f"ok-nte 更新流程出错：{exc}", "error")
            all_ok = False
    od = upd.get("onedragon") or {}
    if od.get("enabled", True):
        try:
            if force or od.get("apply", upd.get("apply", True)):
                all_ok = apply_onedragon_update(od, log) and all_ok
            else:
                report_onedragon_version(od, log)
        except Exception as exc:  # noqa: BLE001
            log(f"OneDragon 更新流程出错：{exc}", "error")
            all_ok = False
    mx = upd.get("maaend") or {}
    if mx.get("enabled", True):
        try:
            report_maaend_update(mx, log)
        except Exception as exc:  # noqa: BLE001
            log(f"MaaEnd 版本检查出错：{exc}", "warn")
    return all_ok


def check_updates(cfg: dict) -> list[str]:
    """检查三个工具是否有新版本（只报告，不安装）。返回人类可读的提示行列表。

    网络不通或超时时安静跳过，不阻塞主流程。
    """
    import json as _json

    notices: list[str] = []
    upd = update_settings(cfg)
    http_proxy = str(upd.get("http_proxy") or "").strip()
    if http_proxy:
        os.environ.setdefault("HTTP_PROXY", http_proxy)
        os.environ.setdefault("HTTPS_PROXY", http_proxy)
    git_env = _git_env()

    # ---- ok-nte：问启动器要真实的最新版本号 ----
    # 不能再用 app.json 里的 available_versions：那是上次更新时写下的快照，会过期
    # （实测它写着 v1.4.15，远端早就 v1.4.16 了，于是报告「已是最新」）。
    try:
        nte = upd.get("oknte") or {}
        cur = str(_read_json_file(nte.get("app_json") or "").get("current_version") or "")
        versions, err = oknte_version_list(nte)
        latest = versions[0] if versions else ""
        ct, lt = _ver_tuple(cur), _ver_tuple(latest)
        if not latest:
            notices.append(f"ok-nte 版本检查失败（{err or '拿不到版本列表'}）")
        elif ct and lt and lt > ct:
            notices.append(f"ok-nte 有新版本：当前 {cur} → 最新 {latest}"
                           f"（https://ok-script.com/ok-nte）")
        else:
            notices.append(f"ok-nte 已是最新（{cur or '未知'}）")
    except Exception:
        pass

    # ---- MaaEnd / MXU：interface.json 里的 version ↔ GitHub 最新 release ----
    if cfg.get("update_check", {}).get("check_github", True):
        try:
            iface = _json.loads(
                Path(r"F:\Tools\MaaEnd-win-x86_64-v2.11.0\interface.json")
                .read_text(encoding="utf-8", errors="replace"))
            cur = str(iface.get("version") or "")
            rel = _http_json("https://api.github.com/repos/MaaXYZ/MaaEnd/releases/latest")
            if rel:
                tag = str(rel.get("tag_name") or "")
                ct, rt = _ver_tuple(cur), _ver_tuple(tag)
                if ct and rt and rt > ct:
                    notices.append(f"MaaEnd(MXU) 有新版本：当前 {cur} → 最新 {tag}"
                                   f"（{rel.get('html_url') or ''}）")
                elif cur:
                    notices.append(f"MaaEnd(MXU) 已是最新（{cur}）")
            else:
                notices.append("MaaEnd 版本检查失败（无网络或 GitHub 不可达）")
        except Exception:
            pass

        # ---- OneDragon：本地是 git 仓库，用 ls-remote 比一下 main ----
        try:
            od = r"F:\Tools\ZenlessZoneZero-OneDragon-v2.4.6-Full-Environment"
            local = _run_capture(["git", "-C", od, "rev-parse", "--short", "HEAD"],
                                 15, env=git_env)[1].strip()
            remote = _run_capture(["git", "-C", od, "ls-remote", "origin", "refs/heads/main"],
                                  12, env=git_env)[1].strip()
            rhash, why = _parse_ls_remote(remote)
            rg = rhash[:7]
            if rg and local and rg != local[:len(rg)]:
                notices.append(f"OneDragon 有代码更新：本地 {local} → 远端 {rg}"
                               f"（启动器自带『更新』按钮，或 git pull 后重启）")
            elif not rg:
                # 远端拿不到（网络不通/超时）时不能报「已是最新」——那会给人错误的安全感
                notices.append(f"OneDragon 版本检查失败（{why[:60]}），跳过")
            elif local:
                notices.append(f"OneDragon 已是最新（{local}）")
        except Exception:
            pass

    return notices


# --------------------------------------------------------------------------- #
# 编排线程
# --------------------------------------------------------------------------- #
def stage_argv(stage: dict) -> list[str]:
    """阶段启动命令：优先 "cmd" 数组，其次 "path" + "args"。

    cmd 写法用来表达「解释器 + 模块 + 参数」这类命令行（三个工具真正免点击的入口
    都是命令行，不是 GUI exe）。
    """
    cmd = stage.get("cmd")
    if cmd:
        return [str(a) for a in cmd]
    exe = (stage.get("path") or "").strip()
    if not exe:
        return []
    return [exe, *[str(a) for a in (stage.get("args") or [])]]


class Orchestrator(threading.Thread):
    def __init__(self, cfg: dict, q: "queue.Queue[Ev]", from_task: bool = True):
        super().__init__(daemon=True, name="orchestrator")
        self.cfg = cfg
        self.q = q
        # from_task=False 表示「人手动跑的」（双击快捷方式 / 界面点开始 / 命令行不带 --from-task）：
        # 这种时候跑完只弹提示，绝不自动关机/休眠 —— 关机只留给计划任务到点自动跑那一轮。
        self.from_task = bool(from_task)
        self.stages: list[dict] = list(cfg.get("stages") or [])
        self.series = Series(notifier=self.log)
        self.lock = threading.Lock()
        self._stop_ev = threading.Event()
        self._skip_ev = threading.Event()
        self._confirm_ev = threading.Event()
        self._owned_proc = None   # 本阶段由我们启动的子进程（收尾时按 PID 结束）
        self.state = {
            "running": False, "finished": False, "index": -1,
            "current": "", "status": "", "started_at": None,
        }

    # ---- UI -> 线程 ------------------------------------------------------ #
    def request_stop(self):
        self._stop_ev.set()
        self._skip_ev.set()
        self._confirm_ev.set()

    def request_skip(self):
        self._skip_ev.set()
        self._confirm_ev.set()

    def request_confirm(self):
        """用户点了工具界面里的『开始』按钮。"""
        self._confirm_ev.set()

    # ---- 事件 ------------------------------------------------------------ #
    def put(self, kind: str, text: str = "", **kw):
        self.q.put(Ev(kind=kind, text=text, **kw))

    def log(self, text: str, level: str = "info", stage: int = -1):
        _file_log(text, level)
        self.put("log", text, level=level, stage=stage)

    def set_stage(self, idx: int, status: str, detail: str = ""):
        with self.lock:
            self.state["index"] = idx
            self.state["current"] = (self.stages[idx].get("name") if 0 <= idx < len(self.stages) else "")
            self.state["status"] = status
        if detail:
            _file_log(f"  <{status}> {detail}", "stage")
        self.put("stage", stage=idx, status=status, detail=detail)

    # ---- 主流程 ---------------------------------------------------------- #
    def run(self):
        try:
            self._run()
        except Exception:  # noqa: BLE001
            self.log("编排线程异常:\n" + traceback.format_exc(), "error")
            self._finalize(force_fail=True)
        finally:
            keep_awake(False)

    def _check_updates_guarded(self, cfg: dict, limit: float = 60.0) -> list[str]:
        """在守护线程里做版本检查，最多等 limit 秒。

        版本检查要联网；实测网络不通时 `git ls-remote` 会把整条链卡死在第一步（比不检查
        版本糟糕得多）。所以超时就直接放弃，照样往下跑。
        """
        box: list[list[str]] = []

        def worker():
            try:
                box.append(check_updates(cfg))
            except Exception:  # noqa: BLE001
                box.append([])

        t = threading.Thread(target=worker, daemon=True, name="update-check")
        t.start()
        t.join(limit)
        if t.is_alive():
            self.log(f"版本检查超过 {limit:.0f} 秒仍未返回，跳过（不影响后续流程）。", "warn")
            return []
        return box[0] if box else []

    def _apply_updates_guarded(self, cfg: dict) -> bool:
        """在守护线程里把三个工具升到最新，最多等 total_timeout_sec 秒。

        升级要下载、要等 git，慢起来没上限。所以放在子线程里跑并且设总时限：
        超时就不等了，让主流程先开跑（升级线程继续在后台），别为一晚上的自动化
        堵在一个更新上。
        """
        upd = update_settings(cfg)
        limit = float(upd.get("total_timeout_sec") or 1800)
        box: list[bool] = []

        def worker():
            try:
                box.append(apply_updates(cfg, self.log))
            except Exception as exc:  # noqa: BLE001
                self.log(f"更新流程出错：{exc}\n{traceback.format_exc()}", "error")
                box.append(False)

        t0 = time.time()
        t = threading.Thread(target=worker, daemon=True, name="update-apply")
        t.start()
        t.join(limit)
        if t.is_alive():
            self.log(f"更新流程超过 {limit / 60:.0f} 分钟还没结束，先往下跑"
                     f"（更新线程留在后台继续）。", "warn")
            return False
        self.log(f"更新流程结束（用时 {time.time() - t0:.0f} 秒）"
                 f"{'，全部就绪' if box and box[0] else '，有工具没更上（不影响开跑）'}。")
        return bool(box and box[0])

    def _is_oknte_stage(self, stage: dict) -> bool:
        """这个阶段跑的是不是 ok-nte（名字或 exe 路径里带 nte）。"""
        text = f"{stage.get('name') or ''} {stage.get('path') or ''}".lower()
        return "nte" in text

    def _tool_self_updating(self, stage: dict) -> bool:
        """这个阶段的工具是不是正在「自我更新」。

        目前只有 ok-nte 的启动器会在 app.json 里写 update_state=updating。更新期间
        它不写业务日志，硬判停滞会误杀（2026-10-21 第三阶段就是这么挂的）。
        """
        if not self._is_oknte_stage(stage):
            return False
        try:
            nte = update_settings(self.cfg).get("oknte") or {}
            meta = _read_json_file(nte.get("app_json") or "")
        except Exception:  # noqa: BLE001
            return False
        return str(meta.get("update_state") or "").lower() == "updating"

    def _run(self):
        _file_log("=" * 72, "run")
        _file_log(f"开始执行  PID={os.getpid()}  管理员={IS_ADMIN}  阶段数={len(self.stages)}"
                  f"  来源={'计划任务（跑完可执行关机/休眠）' if self.from_task else '手动（跑完不碰电源）'}"
                  f"  启用={[s.get('name') for s in self.stages if s.get('enabled', True)]}", "run")
        self.state["running"] = True
        self.state["started_at"] = time.time()
        keep_awake(True)
        total = len(self.stages)
        self.log(f"===== 开始执行（共 {total} 个阶段） =====")
        if not IS_ADMIN:
            self.log("提示：当前不是管理员权限。操作游戏窗口/关机可能失败，"
                     "请双击「以管理员运行.pyw」或用 run_auto_daily.bat。", "warn")

        # 更新阶段：必须在三个阶段之前做完。
        # 2026-10-21 就是吃了这个亏 —— ok-nte 跑到一半撞上它自己的自动更新
        # （v1.4.15 → v1.4.16），更新期间它一行日志都不写，30 分钟后被当成停滞杀掉。
        upd = update_settings(self.cfg)
        if upd.get("enabled", True):
            if upd.get("apply", True):
                self.log("先检查三个工具的新版本（默认只报告，不安装；要装用 --update-only）…")
                self._apply_updates_guarded(self.cfg)
            else:
                try:
                    self.log("检查工具/脚本是否有更新（配置里只报告，不安装）…")
                    for n in self._check_updates_guarded(self.cfg):
                        self.log("  " + n,
                                 "warn" if ("有新版本" in n or "有代码更新" in n) else "info")
                except Exception as exc:  # noqa: BLE001
                    self.log(f"更新检查跳过: {exc}", "warn")

        failed: list[str] = []   # 未成功的阶段名，收尾提示里要如实说出来
        skipped: list[str] = []
        for idx, stage in enumerate(self.stages):
            if self._stop_ev.is_set():
                break
            name = stage.get("name") or f"阶段{idx + 1}"
            if not stage.get("enabled", True):
                self.set_stage(idx, "skipped", "配置中已禁用")
                self.log(f"跳过（已禁用）: {name}", "warn")
                skipped.append(name)
                continue
            ok = self._run_stage(idx, stage)
            if self._stop_ev.is_set():
                break
            self.log(f"阶段结束: {name} -> {'成功' if ok else '未成功'}", "ok" if ok else "error")
            if not ok:
                failed.append(name)

        self.state["running"] = False
        if self._stop_ev.is_set():
            self.log("已被用户停止。", "warn")
            self.put("done", "已停止", success=False)
        else:
            self._finalize(force_fail=False, failed=failed, skipped=skipped)

    # ---- 单阶段 ---------------------------------------------------------- #
    def _run_stage(self, idx: int, stage: dict) -> bool:
        name = stage.get("name") or f"阶段{idx + 1}"
        self.set_stage(idx, "running", "准备启动")
        self._owned_proc = None
        self.log("")
        self.log(f"########## 阶段 {idx + 1}/{len(self.stages)}：{name} ##########")
        if stage.get("description"):
            self.log(f"说明: {stage['description']}")

        # 0) 异环：先把 ok-nte 的更新方式钉成「手动」——没网时它不会因为自动更新失败
        #    而拒绝启动（2026-10-27 就是更新失败 → 整个应用不启动 → 日常白跑）。
        if self._is_oknte_stage(stage):
            ensure_oknte_manual_update(update_settings(self.cfg).get("oknte") or {},
                                       lambda text, level="info": self.log(text, level))

        # 0.5) 清掉上一次残留的旧实例（ok-nte 是单实例的：旧实例还在时，新实例会被它接管，
        #      既不跑日常也不写日志 —— 2026-10-24 那一轮就这么白跑的）
        kbl = stage.get("kill_before_launch")
        if kbl:
            names = (kbl.get("names") if isinstance(kbl, dict) else kbl) or []
            contains = (kbl.get("cmdline_contains") if isinstance(kbl, dict) else []) or []
            killed = kill_matching_processes(list(names), list(contains))
            if killed:
                self.log("启动前清掉残留的旧实例: " + ", ".join(killed), "warn")
            else:
                self.log("启动前检查: 没有残留的旧实例。")

        # 1) 预启动：把游戏/启动器先拉起来（异环这类工具不会自己开游戏）
        pre_launch = stage.get("pre_launch") or {}
        if pre_launch.get("cmd"):
            self._pre_launch(idx, name, pre_launch)

        # 2) 前置条件：需要游戏窗口已存在
        pre = stage.get("require_window") or {}
        wait_before = float(stage.get("wait_window_before_launch_sec") or 0)
        if pre:
            self.set_stage(idx, "wait_game", "等待游戏窗口")
            if not self._wait_for_window(stage, pre, name):
                return False

        # 3)~7) 启动 → 等完成。
        # 允许「启动后很快就非 0 退出」时重试一次：OneDragon 的启动器每次启动都会自己
        # git fetch，一旦它把代码切到新版本，可能当场退出等重启（实测 2026-10-24/25/26
        # 三轮阶段 1 都是启动 3 秒后 exit code=1）。这只是「需要再拉一次」，不是真失败。
        relaunch_left = int(stage.get("relaunch_if_quick_exit") or 0)
        quick_exit_sec = float(stage.get("quick_exit_sec") or 120)
        stage_t0 = time.time()
        while True:
            # 3) 启动工具
            proc = self._launch(stage, idx)
            self._owned_proc = proc
            if proc is None and self._build_argv(stage):
                return False

            # 4) 可选：等待工具窗口出现
            win = stage.get("wait_window") or {}
            if win:
                self.set_stage(idx, "wait_window", "等待工具窗口")
                if not self._wait_for_tool_window(stage, win, name):
                    pass  # 只记录，不判失败

            if wait_before:
                self.log(f"启动后等待 {wait_before:.0f} 秒再监测…")
                if self._sleep_interruptible(wait_before):
                    return False

            # 5) 记录日志基线
            p = self.series.snapshot(stage)
            if p is not None:
                self.log(f"监测日志: {p}")
            elif not stage.get("wait_process_exit"):
                self.log("未找到监测日志文件，将只依据进程状态判断。", "warn")

            # 6) 需要用户点工具界面里的『开始』
            manual = stage.get("manual_start") or {}
            if manual.get("enabled"):
                self.set_stage(idx, "wait_click", manual.get("hint") or "等待点击开始")
                self._confirm_ev.clear()
                prompt_after = float(manual.get("prompt_after_sec") or 0)
                if prompt_after:
                    self.log(f"{prompt_after:.0f} 秒后仍未开始，将提醒你。")
                t0 = time.time()
                while not self._confirm_ev.is_set():
                    if self._stop_ev.is_set():
                        return False
                    if self._skip_ev.is_set():
                        self.log("已跳过本阶段。", "warn")
                        self._skip_ev.clear()
                        return False
                    if prompt_after and time.time() - t0 > prompt_after:
                        prompt_after = 0
                        self.put("confirm", name, stage=idx)
                    time.sleep(0.2)
                self._confirm_ev.clear()
                self.log("已确认开始，重新记录日志基线并开始等待完成…")
                self.series.snapshot(stage)

            # 7) 等完成
            ok = self._wait_done(idx, stage, proc, name)
            if ok or relaunch_left <= 0 or self._stop_ev.is_set():
                return ok
            rc = None
            try:
                rc = proc.poll() if proc is not None else None
            except Exception:  # noqa: BLE001
                rc = None
            ran = time.time() - stage_t0
            if rc is None or rc == 0 or ran > quick_exit_sec:
                return ok
            relaunch_left -= 1
            self.log(f"工具启动 {ran:.0f} 秒就以 exit code={rc} 退出"
                     f"（像是它自己刚更新完、需要再拉一次），重试（还剩 {relaunch_left} 次）…",
                     "warn")
            if self._sleep_interruptible(5):
                return False

    def _wait_for_window(self, stage: dict, pre: dict, name: str) -> bool:
        cls_sub = pre.get("class_contains") or ""
        title_sub = pre.get("title_contains") or ""
        timeout = float(pre.get("timeout_sec") or 0)
        poll = float(pre.get("poll_sec") or 3)
        hint = pre.get("hint") or "请启动游戏并进入主界面"
        if not cls_sub and not title_sub:
            # 全自动阶段：工具自己会拉起游戏，不需要等窗口就位
            self.log("本阶段无需预先准备游戏窗口，直接启动。")
            return True
        # 到点还没等到游戏窗口时，是否继续（不阻塞）启动工具。0 = 立即继续。
        # 这样「第一个游戏在跑的时候才手动开后面的游戏」不会把整条链卡死。
        proceed_after = pre.get("proceed_after_sec")
        proceed_after = 0.0 if proceed_after is None else float(proceed_after)
        t0 = time.time()
        warned = False
        while True:
            if self._stop_ev.is_set():
                return False
            if self._skip_ev.is_set():
                self.log("已跳过本阶段（未检测到游戏窗口）。", "warn")
                self._skip_ev.clear()
                return False
            if window_found(cls_sub, title_sub):
                self.log(f"已检测到游戏窗口（{hint}）。")
                return True
            elapsed = time.time() - t0
            if timeout and elapsed > timeout:
                self.set_stage(stage.get("name", name), "failed", "等待游戏窗口超时")
                self.log(f"等待游戏窗口超时（{timeout:.0f}s）：{hint}", "error")
                return False
            if proceed_after and elapsed > proceed_after:
                self.log(f"仍未检测到游戏窗口（{hint}），按配置继续启动工具；"
                         f"请尽快把游戏打开，否则本阶段可能一直等不到完成标记。", "warn")
                self.series.snapshot(stage)
                return True
            if not warned:
                warned = True
                self.log(f"等待游戏窗口出现…（{hint}）", "warn")
                self.put("confirm", f"等待 {stage.get('name') or name} 的游戏窗口：{hint}",
                         stage=-1)
            time.sleep(poll)

    def _wait_for_tool_window(self, stage: dict, win: dict, name: str) -> bool:
        cls_sub = win.get("class_contains") or ""
        title_sub = win.get("title_contains") or ""
        timeout = float(win.get("timeout_sec") or 60)
        t0 = time.time()
        while time.time() - t0 < timeout:
            if self._stop_ev.is_set():
                return False
            if window_found(cls_sub, title_sub):
                self.log(f"工具窗口已出现（{title_sub or cls_sub}）。")
                return True
            time.sleep(2)
        self.log(f"未检测到工具窗口（{title_sub or cls_sub}），继续按日志监测。", "warn")
        return False

    def _build_argv(self, stage: dict) -> list[str]:
        """阶段启动命令。

        两种写法都支持：
          - "cmd": ["exe", "arg1", ...]           —— 任意命令行（可带环境变量、模块调用）
          - "path" + "args": "exe" / ["arg1"]     —— 旧写法，等价于 cmd
        返回空列表表示该阶段不启动任何进程（纯日志监测）。
        """
        return stage_argv(stage)

    def _popen(self, argv: list[str], cwd: str, env_extra: dict | None):
        """统一的子进程启动：脱离本进程、丢弃标准输入输出、附加环境变量。"""
        env = os.environ.copy()
        for k, v in (env_extra or {}).items():
            env[str(k)] = str(v)
        return subprocess.Popen(
            argv, cwd=cwd, env=env,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL, close_fds=True,
            creationflags=0x00000008 if IS_WINDOWS else 0,  # DETACHED_PROCESS
        )

    def _launch(self, stage: dict, idx: int):
        argv = self._build_argv(stage)
        if not argv:
            self.log("该阶段未配置启动命令，仅做日志监测。", "warn")
            return None
        exe = argv[0]
        if not Path(exe).exists():
            self.set_stage(idx, "failed", "启动文件不存在")
            self.log(f"启动文件不存在: {exe}", "error")
            return None
        cwd = stage.get("cwd") or str(Path(exe).parent)
        self.log(f"启动: {' '.join(argv)}")
        if stage.get("env"):
            self.log(f"附加环境变量: {stage['env']}")
        try:
            proc = self._popen(argv, cwd, stage.get("env"))
        except Exception as exc:  # noqa: BLE001
            self.set_stage(idx, "failed", f"启动失败: {exc}")
            self.log(f"启动失败: {exc}", "error")
            return None
        self.log(f"已启动，PID={proc.pid}")
        return proc

    def _pre_launch(self, idx: int, name: str, pre: dict) -> None:
        """阶段前置动作：把游戏/启动器先拉起来（例如异环必须先把游戏开着）。

        pre.if_not_running : 该进程名已在运行时跳过（避免重复启动游戏）
        pre.wait_sec       : 启动后固定等待秒数
        pre.wait_until_exit: 等这个前置命令自己跑完（例如 ok-nte 的 LauncherTask
                             要拉起启动器、点「开始游戏」、等游戏窗口，跑完自己退出）
        pre.wait_timeout_sec: 上面的等待上限，超过就继续往下走（默认 600 秒）
        """
        gate = (pre.get("if_not_running") or "").strip()
        if gate and process_running(gate):
            self.log(f"{gate} 已在运行，跳过预启动。")
            return
        argv = [str(a) for a in (pre.get("cmd") or [])]
        if not argv:
            return
        exe = argv[0]
        if not Path(exe).exists():
            self.log(f"预启动文件不存在: {exe}", "warn")
            return
        cwd = pre.get("cwd") or str(Path(exe).parent)
        self.set_stage(idx, "pre_launch", "预启动游戏")
        self.log(f"预启动: {' '.join(argv)}")
        try:
            proc = self._popen(argv, cwd, pre.get("env"))
            self.log(f"预启动成功，PID={proc.pid}")
        except Exception as exc:  # noqa: BLE001
            self.log(f"预启动失败: {exc}", "warn")
            return
        wsec = float(pre.get("wait_sec") or 0)
        if wsec:
            self.log(f"预启动后等待 {wsec:.0f} 秒…")
            self._sleep_interruptible(wsec)
        if pre.get("wait_until_exit"):
            limit = float(pre.get("wait_timeout_sec") or 600)
            self.log(f"等待前置命令自己跑完（最多 {limit:.0f} 秒）…")
            t0 = time.time()
            while proc.poll() is None:
                if self._stop_ev.is_set():
                    break
                if time.time() - t0 >= limit:
                    self.log(f"前置命令超过 {limit:.0f} 秒仍未结束，继续往下走。", "warn")
                    break
                self._sleep_interruptible(1)
            else:
                self.log(f"前置命令已结束（exit code={proc.returncode}）。")

    def _wait_done(self, idx: int, stage: dict, proc, name: str) -> bool:
        timeout = float(stage.get("timeout_sec") or 0)
        idle_timeout = float(stage.get("idle_timeout_sec") or 0)
        poll = float(stage.get("poll_sec") or 2)
        wait_exit = bool(stage.get("wait_process_exit"))
        exit_codes = stage.get("success_exit_codes")
        exit_ok = bool(stage.get("exit_ok_on_success_marker", False))
        exe_name = Path(stage.get("path") or "").name
        watch_proc = stage.get("process_name") or exe_name

        # 完成确认（settle）：命中完成标记后，还必须满足
        #   - 距命中至少 settle_min_sec 秒
        #   - 日志文件在 settle_sec 秒内没有新增内容（说明真的静下来了）
        # 用于避免「一条龙』主流程报『全部结束』后仍在体力刷本」这类提前判定。
        settle = float(stage.get("settle_sec") or 0)
        settle_min = float(stage.get("settle_min_sec") or 0)
        no_settle_when_exit = bool(stage.get("settle_skip_if_process_exit", True))
        # 失败宽限期：阶段开始后的这段时间里，命中 failure_patterns 不判失败。
        # 用途：ok-nte 在游戏还没起来时会刷「capture initialization is incomplete」，
        # 但那是会自愈的重试，不该当成失败。
        fail_min = float(stage.get("failure_min_sec") or 0)
        fail_grace_logged = False
        # 「工具自己把程序关掉」是否算本阶段完成。
        # MaaEnd/MXU 可以在任务列表结尾挂一个内置的『结束进程(自己)』，跑完就整个程序退出；
        # 这时进程退出本身就是最可靠的完成信号（比日志标记还硬），必须接受它。
        success_on_exit = bool(stage.get("success_on_process_exit", False))
        success_on_exit_min = float(stage.get("success_on_exit_min_sec") or 60)
        # 收尾确认的硬上限。用途：有些工具跑完日常后日志仍在刷心跳（MXU 就会），
        # 于是「日志静下来了」这个条件永远不成立 —— 实测终末地阶段因此白等了 22 分钟。
        settle_max = float(stage.get("settle_max_sec") or 0)
        if settle_max <= 0:
            settle_max = (settle * 2 + 60) if settle else 0

        self.set_stage(idx, "waiting", "等待日常完成")
        t0 = time.time()
        last_change = t0
        last_size = -1
        marker = None
        status = "wait"
        detail = ""
        exit_code = None
        exit_logged = False
        marker_at = None          # 命中完成标记的时刻
        marker_size = -1          # 命中时的日志大小
        settled = False           # 是否通过了收尾确认
        settle_base = None        # 命中后见过的最大日志大小
        settle_last_grow = None   # 日志最后一次变大的时刻
        early_exit_logged = False # 「过早退出，不算完成」只告警一次
        idle_grace = 0.0          # 工具自我更新时额外给的停滞宽限（秒）
        idle_grace_logged = False # 宽限只说明一次，不要每分钟刷屏

        while True:
            if self._stop_ev.is_set():
                return False
            if self._skip_ev.is_set():
                self.log("已跳过本阶段（等待完成阶段）。", "warn")
                self._skip_ev.clear()
                return False

            # 进程退出
            if proc is not None:
                try:
                    rc = proc.poll()
                except Exception:
                    rc = None
                if rc is not None:
                    if not exit_logged:
                        exit_logged = True
                        exit_code = rc
                        self.log(f"启动器进程已退出（exit code={rc}）。")
                    if wait_exit:
                        ok = True
                        if exit_codes is not None:
                            ok = rc in exit_codes
                        self.set_stage(idx, "ok" if ok else "failed",
                                       f"进程退出 {rc}")
                        self._teardown(idx, stage, name, ok, rc, exit_ok)
                        return ok
                    if success_on_exit and not settled:
                        ran = time.time() - t0
                        if ran < success_on_exit_min:
                            if not early_exit_logged:
                                early_exit_logged = True
                                self.log(f"进程在 {ran:.0f} 秒内就退出了"
                                         f"（不足 {success_on_exit_min:.0f} 秒），不按完成处理。", "warn")
                        else:
                            if rc not in (0, None):
                                self.log(f"进程退出码为 {rc}（非 0），但已运行 {ran / 60:.1f} 分钟，"
                                         f"按配置仍视为本阶段完成。", "warn")
                            self.log(f"工具已自行退出（exit code={rc}，已运行 {ran / 60:.1f} 分钟），"
                                     f"按配置视为本阶段完成。")
                            marker = f"工具自行退出（exit code={rc}）"
                            status = "ok"
                            settled = True
                            break

            # 日志监测
            status, line, detail = self.series.scan(stage, {})

            # 首次命中完成标记
            if status == "ok" and marker_at is None:
                marker = line
                if not settle:
                    break
                marker_at = time.time()
                try:
                    _p = self.series.find_logfile(stage)
                    marker_size = _p.stat().st_size if _p is not None else -1
                except Exception:
                    marker_size = -1
                self.log(f"检测到完成标记: {first_line(line)}")
                self.log(f"按配置再等 {settle:.0f} 秒确认任务真的收尾…")
                self.set_stage(idx, "settling",
                               f"已完成，确认收尾中（0s / {int(settle)}s）")
                time.sleep(poll)
                continue

            # 已命中完成标记后的收尾确认。
            # 注意：这一整段必须独立于本次 scan 的结果！命中之后日志通常不再有新增内容，
            # scan() 会一直返回 "wait"，如果把收尾判定塞在 status == "ok" 分支里，
            # 就再也不会被重新求值 —— 实测阶段 1 因此白等了 19 分钟（标记早已命中）。
            if marker_at is not None:
                aged = time.time() - marker_at
                cur_size = None
                try:
                    _p = self.series.find_logfile(stage)
                    if _p is not None:
                        cur_size = _p.stat().st_size
                except Exception:
                    cur_size = None
                # 静默判定：基准取「本次真正看到的大小」，只要变大就把计时往后推。
                # 早先直接和 marker_size（命中那一刻的大小）比 —— 那一刻若取不到文件就是 -1，
                # 或者日志被轮转到新文件，这个比较会永远为假，收尾确认就永远通不过
                # （实测终末地阶段因此白等了 22 分钟）。
                if cur_size is not None and (settle_base is None or cur_size > settle_base):
                    settle_base = cur_size
                    settle_last_grow = time.time()
                if settle_last_grow is None:
                    settle_last_grow = marker_at
                silent_for = time.time() - settle_last_grow
                quiet = silent_for >= settle
                proc_gone = False
                if no_settle_when_exit and proc is not None:
                    try:
                        proc_gone = proc.poll() is not None
                    except Exception:
                        proc_gone = False
                capped = bool(settle_max and aged >= settle_max and not quiet)
                if proc_gone or (aged >= settle_min and (quiet or capped)):
                    if capped:
                        self.log(f"收尾确认达到上限：命中标记已 {aged:.0f} 秒，日志仍在增长"
                                 f"（上限 {settle_max:.0f} 秒），放行进入下一阶段。", "warn")
                    elif proc_gone and not quiet:
                        self.log(f"工具进程已退出，判定收尾完成（{aged:.0f}s）。")
                    else:
                        self.log(f"收尾确认通过（静默 {silent_for:.0f}s / 距命中 {aged:.0f}s）。")
                    settled = True
                    break
                self.set_stage(idx, "settling",
                               f"已完成，确认收尾中（{int(aged)}s / {int(settle)}s"
                               + (f"，上限 {int(settle_max)}s" if settle_max else "") + "）")
                time.sleep(poll)
                continue

            if status == "fail":
                if fail_min and (time.time() - t0) < fail_min:
                    if not fail_grace_logged:
                        fail_grace_logged = True
                        self.log(f"出现疑似失败行，但仍在 {fail_min:.0f} 秒宽限期内，继续观察: "
                                 f"{first_line(line)}", "warn")
                    status = "wait"
                else:
                    marker = line
                    self.log(f"检测到失败迹象: {first_line(line)}", "error")
                    break

            # 日志增长即视为“有动静”
            try:
                p = self.series.find_logfile(stage)
                if p is not None:
                    size = p.stat().st_size
                    if size != last_size:
                        last_size = size
                        last_change = time.time()
            except Exception:
                pass

            # 进程消失 + 没有日志可等
            if watch_proc and not process_running(watch_proc) and not stage.get("log_glob") and not stage.get("log_file"):
                self.log(f"进程 {watch_proc} 已不存在，按完成处理。")
                self.set_stage(idx, "ok", "进程已退出")
                return True

            elapsed = time.time() - t0
            if timeout and elapsed > timeout:
                self.log(f"等待超时（{timeout / 60:.0f} 分钟）：{name}", "error")
                break
            # 工具有可能在跑的时候自己升级（ok-nte 就是：更新期间一行日志都不写）。
            # 遇到这种情况不要立刻判停滞，先给一段额外宽限，避免 2026-10-21 那种
            # 「第三阶段日志 30 分钟没动 → 判停滞 → 杀掉正在更新的进程」的误杀。
            idle_for = time.time() - last_change
            if idle_timeout and idle_for > idle_timeout:
                if (idle_for <= idle_timeout + 120 and not idle_grace_logged
                        and self._tool_self_updating(stage)):
                    idle_grace = max(idle_grace,
                                     float(stage.get("self_update_grace_sec") or 900))
                    idle_grace_logged = True
                    self.log(f"日志 {idle_timeout / 60:.0f} 分钟没动，但工具报告「正在自我更新」，"
                             f"再宽限 {idle_grace / 60:.0f} 分钟。", "warn")
                if idle_for > idle_timeout + idle_grace:
                    self.log(f"日志 {idle_timeout / 60:.0f} 分钟无更新，判定为停滞。", "error")
                    break
            self.set_stage(idx, "waiting",
                           f"等待日常完成（已 {int(elapsed // 60)}m{int(elapsed % 60):02d}s）")
            time.sleep(poll)

        if status == "ok" or settled:
            self.log(f"检测到完成标记: {first_line(marker)}")
            self.set_stage(idx, "ok", f"日常完成（用时 {self._elapsed(t0)}）")
            ok = True
        else:
            reason = detail or ("等待超时" if status == "wait" else "检测到失败")
            self.log(f"阶段未确认完成：{reason}", "error")
            self.set_stage(idx, "failed", reason)
            ok = False

        # 8) 收尾：结束工具进程 / 处理失败
        self._teardown(idx, stage, name, ok, exit_code, exit_ok)
        if not ok and stage.get("pause_on_failure", True):
            self.set_stage(idx, "wait_click", "等待确认是否继续")
            self.log("该阶段未成功。请在界面选择：继续下一阶段 / 重试本阶段 / 停止。", "warn")
            action = self._await_user_decision(stage, name)
            if action == "retry":
                self.log("按用户要求重试本阶段…")
                return self._run_stage(idx, stage)
            if action == "stop":
                self._stop_ev.set()
                return False
            return True
        return ok

    def _await_user_decision(self, stage: dict, name: str) -> str:
        """失败后暂停，等用户在界面上点『继续』或『跳过』；跳过=停止。"""
        self._skip_ev.clear()
        self._confirm_ev.clear()
        timeout = None
        while True:
            if self._stop_ev.is_set():
                return "stop"
            if self._confirm_ev.is_set():
                self._confirm_ev.clear()
                return "continue"
            if self._skip_ev.is_set():
                self._skip_ev.clear()
                return "stop"
            if timeout is None:
                timeout = time.time() + 3600 * 12  # 最多等 12 小时
            elif time.time() > timeout:
                return "stop"
            time.sleep(0.3)

    def _teardown(self, idx: int, stage: dict, name: str, ok: bool,
                  exit_code, exit_ok: bool) -> None:
        # 1) 先结束「本阶段由我们自己启动的那个进程」——按 PID 精确结束。
        #    注意：绝不能用进程名 python.exe 去猜，编排器自己可能就是 python。
        proc = getattr(self, "_owned_proc", None)
        if stage.get("kill_owned_process", True) and proc is not None:
            try:
                if proc.poll() is None:
                    self.log(f"结束本阶段启动的进程（PID={proc.pid}）…")
                    proc.kill()
                else:
                    self.log(f"本阶段启动的进程已自行退出（PID={proc.pid}）。")
            except Exception as exc:  # noqa: BLE001
                self.log(f"结束 PID={proc.pid} 失败: {exc}", "warn")
        self._owned_proc = None

        names = [n for n in (stage.get("close_processes") or []) if n]
        names += [n for n in (stage.get("close_extra_processes") or []) if n]
        names = list(dict.fromkeys(names))  # 去重、保持顺序
        if not names:
            return
        if not ok and not stage.get("close_on_failure", True):
            return
        wait = float(stage.get("close_wait_sec") or 3)
        self.log(f"结束进程: {', '.join(names)}")
        for n in names:
            kill_process(n)
        time.sleep(wait)
        left = [n for n in names if process_running(n)]
        if left:
            self.log(f"以下进程仍在运行: {', '.join(left)}", "warn")
        else:
            self.log("相关进程已全部结束。")

    # ---- 收尾 ------------------------------------------------------------ #
    def _finalize(self, force_fail: bool = False, failed: list | None = None,
                  skipped: list | None = None) -> None:
        self.state["finished"] = True
        end = self.cfg.get("on_all_done") or {}
        failed = list(failed or [])
        skipped = list(skipped or [])
        self.log("")
        self.log("===== 全部阶段执行完毕 =====")
        if failed:
            self.log(f"未成功的阶段（{len(failed)}）: {'、'.join(failed)}", "error")
            _file_log(f"执行结束  未成功的阶段: {'、'.join(failed)}", "run")
        elif force_fail:
            self.log("编排线程中途出错（见上面的报错），本次不算成功。", "error")
            _file_log("执行结束  编排线程异常中止", "run")
        else:
            self.log("所有启用的阶段都已成功。", "ok")
            _file_log("执行结束  所有启用的阶段都已成功", "run")
        if not (end.get("enabled", True)):
            self.put("done", "全部阶段结束", success=not force_fail and not failed)
            return

        title = end.get("title") or "日常脚本执行完毕"
        msg = end.get("message") or "三个游戏的日常脚本已依次执行完毕。"
        notes = []
        if failed:
            notes.append("注意：以下阶段未成功 —— " + "、".join(failed) +
                         "（细节见 auto_daily.log）")
        if skipped:
            notes.append("已跳过（配置禁用） —— " + "、".join(skipped))
        if notes:
            msg = msg + "\n\n" + "\n".join(notes)
        self.put("done", msg, success=not force_fail and not failed)

        # 收尾清理：某些启动器会在游戏退出后自己弹出来（异环就是），这里再清一遍
        for n in (end.get("kill_processes") or []):
            if n and process_running(n):
                self.log(f"收尾清理: 结束 {n}")
                kill_process(n)

        secs = int(end.get("countdown_sec") or 60)
        action = (end.get("action") or "none").lower()
        manual_note = ""
        if force_fail and action not in ("none", "", "nothing"):
            # 编排线程自己抛异常了（不是阶段失败）：不许自动关机，免得半夜半途出事还关机
            label = ACTION_LABELS.get(action, action)
            manual_note = f"本次编排中途出错，已跳过自动{label}（细节见 auto_daily.log）。"
            self.log(f"编排异常：跳过电源动作（配置里是『{label}』）。", "warn")
            action = "none"
        if not self.from_task and action not in ("none", "", "nothing"):
            # 手动跑（一键快捷方式 / 界面点开始）不碰电源，只弹提示
            label = ACTION_LABELS.get(action, action)
            manual_note = f"这次是手动运行的，不会自动{label}。"
            self.log(f"手动运行：跳过电源动作（配置里是『{label}』）。")
            action = "none"

        if end.get("show_dialog", True):
            self.log(f"将弹出提示框；{secs} 秒后执行『{action}』。")
            try:
                self._show_dialog(title, msg, secs, action, manual_note)
            except Exception as exc:  # noqa: BLE001
                self.log(f"弹窗失败: {exc}", "warn")

        if action in ("none", "", "nothing"):
            self.log("按配置：不执行关机/重启。")
            return
        if secs > 0:
            self.log(f"倒计时 {secs} 秒后执行 {action}…")
            txt = schedule_shutdown(secs) if action in ("shutdown", "restart") else ""
            if txt:
                self.log(txt, "warn")
            else:
                for _ in range(secs):
                    if self._stop_ev.is_set():
                        break
                    time.sleep(1)
            if action in ("shutdown", "restart"):
                # 已经交给系统倒计时，等待结束
                return
        self.log(shutdown_now(action), "warn")

    def _show_dialog(self, title: str, msg: str, secs: int, action: str = "shutdown",
                     manual_note: str = "") -> None:
        """独立进程弹窗（避免阻塞 tkinter 主线程）。"""
        if manual_note:
            trailer = manual_note          # 手动跑：明说不会关机
        elif action == "shutdown":
            trailer = f"{secs} 秒后自动关机（可在主界面取消）。"
        elif action == "restart":
            trailer = f"{secs} 秒后自动重启（可在主界面取消）。"
        elif action == "hibernate":
            trailer = f"{secs} 秒后自动休眠（可在主界面取消）。"
        elif action == "sleep":
            trailer = f"{secs} 秒后自动睡眠（可在主界面取消）。"
        else:
            trailer = "已全部完成。"
        body = f"{msg}\n\n{trailer}"
        ps = (
            "$ErrorActionPreference='SilentlyContinue';"
            f"Add-Type -AssemblyName System.Windows.Forms;"
            f"[System.Windows.Forms.MessageBox]::Show('{self._ps_escape(body)}',"
            f"'{self._ps_escape(title)}') | Out-Null"
        )
        flags = 0x08000000 if IS_WINDOWS else 0
        try:
            subprocess.Popen(
                ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps],
                creationflags=flags,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
        except Exception:
            # 退路：常规 msg 命令
            subprocess.Popen(["msg", "*", f"{title}: {msg}"], creationflags=flags,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    @staticmethod
    def _ps_escape(s: str) -> str:
        return (s or "").replace("'", "''").replace("\r", " ").replace("\n", " ")

    @staticmethod
    def _elapsed(t0: float) -> str:
        d = int(time.time() - t0)
        return f"{d // 3600}h{(d % 3600) // 60:02d}m{d % 60:02d}s"

    def _sleep_interruptible(self, seconds: float) -> bool:
        end = time.time() + seconds
        while time.time() < end:
            if self._stop_ev.is_set():
                return True
            time.sleep(0.2)
        return False


# --------------------------------------------------------------------------- #
# GUI
# --------------------------------------------------------------------------- #
STATUS_TEXT = {
    "pending": "等待", "running": "运行中", "wait_game": "等待游戏",
    "wait_window": "等待窗口", "wait_click": "等待点击", "waiting": "等待完成",
    "settling": "收尾确认",
    "ok": "完成", "failed": "失败", "skipped": "已跳过", "stopped": "已停止",
}


def set_window_icon(root) -> None:
    """把主窗口/任务栏图标换成项目自带的 `auto_daily.ico`。

    为什么不用 Tk 的 `iconbitmap`：实测 Python 3.12 的 Tk 8.6 上它静默不生效
    （`WM_GETICON` 依然是 0）。这里直接调 Win32 的 LoadImageW + WM_SETICON，稳。
    图标必须用本项目自己的文件 —— 不挂 ok-nte / MaaEnd / OneDragon 的 exe 图标，
    那些目录以后可能被删，图标跟着别人走也不合理。
    """
    if not IS_WINDOWS:
        return
    ico = SCRIPT_DIR / "auto_daily.ico"
    if not ico.is_file():
        return
    try:
        user32 = ctypes.windll.user32
        user32.LoadImageW.restype = ctypes.c_void_p
        user32.LoadImageW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_uint,
                                      ctypes.c_int, ctypes.c_int, ctypes.c_uint]
        WM_SETICON = 0x0080
        LR_LOADFROMFILE, IMAGE_ICON = 0x0010, 1
        ICON_SMALL, ICON_BIG = 0, 1
        inner = root.winfo_id()
        outer = user32.GetParent(inner) or inner
        for which, size in ((ICON_BIG, 32), (ICON_SMALL, 16)):
            hicon = user32.LoadImageW(None, str(ico), IMAGE_ICON, size, size, LR_LOADFROMFILE)
            if hicon:
                for hwnd in {inner, outer}:
                    try:
                        user32.SendMessageW(hwnd, WM_SETICON, which, hicon)
                    except Exception:  # noqa: BLE001
                        pass
    except Exception:  # noqa: BLE001
        pass


def ensure_oknte_manual_update(nte: dict, log) -> bool:
    """把 ok-nte 的更新方式钉成「手动」，**不让它因为自动更新失败而拒绝启动**。

    2026-10-27 的教训：没开 Clash 时它启动时自动更新（v1.4.19 → v1.4.20）失败，于是整个应用
    直接不启动（它自己的错误文案是 `cannot be started because its update to … failed`），
    异环日常当场白跑。

    我们的策略改成「先跑老版本、更新交给人手动做」：每次跑阶段 3 之前把 app.json 里的
    `update_method` 改成 `MANUAL_UPDATE`（只改这一个字段，改前留一份 `app.json.bak-manual`）。
    """
    path = Path(str(nte.get("app_json") or ""))
    meta = _read_json_file(path)
    if not meta:
        return False
    if str(meta.get("update_method") or "").upper() == "MANUAL_UPDATE":
        return True
    old = str(meta.get("update_method") or "")
    try:
        bak = path.parent / (path.name + ".bak-manual")
        if not bak.is_file() and path.is_file():
            bak.write_bytes(path.read_bytes())        # 只留第一次的原样备份
        meta["update_method"] = "MANUAL_UPDATE"
        path.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        log(f"ok-nte 的更新方式已改成「手动」（原来是 {old or '空'}）："
            f"没网时它也会照常启动跑日常，更新请等 Clash 开着时手动做", "warn")
        return True
    except Exception as exc:  # noqa: BLE001
        log(f"改 ok-nte 更新方式失败（不影响继续尝试启动）：{exc}", "warn")
        return False


class App:
    def __init__(self, cfg: dict, cfg_path: Path, auto: bool = False, only: int = 0,
                 from_task: bool = True):
        import tkinter as tk
        from tkinter import ttk

        self.tk = tk
        self.ttk = ttk
        self.cfg = cfg
        self.cfg_path = cfg_path
        self.only = only
        self.from_task = bool(from_task)
        self.q: "queue.Queue[Ev]" = queue.Queue()
        self.orch: Orchestrator | None = None
        self.rows: list[str] = []
        self.shutdown_scheduled = False
        # --auto 的「延时自动开始」句柄：用户先点了 ⚙ 设置就取消它，免得设置窗口刚打开就跑起来
        self._auto_after_id = None

        self.root = tk.Tk()
        self.root.title(cfg.get("title") or "游戏日常编排器")
        self.root.geometry(cfg.get("window_size") or "980x680")
        self.root.minsize(760, 520)
        # 窗口/任务栏图标 = 项目自带的 auto_daily.ico（纯 Win32 设置，见 set_window_icon）。
        # 不依赖任何工具目录，也不挂别人的 exe 图标。
        self.root.after(0, lambda: set_window_icon(self.root))
        self.root.after(600, lambda: set_window_icon(self.root))
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)

        self._build()
        for st in self.cfg.get("stages") or []:
            if st.get("enabled", True):
                self._append_log(f"准备阶段: {st.get('name')} —— {st.get('description', '')}")
        self._append_log(f"配置文件: {cfg_path}")
        self._append_log(f"管理员权限: {'是' if IS_ADMIN else '否'}")
        self.root.after(200, self._pump)
        if auto:
            self._auto_after_id = self.root.after(int(cfg.get("auto_start_delay_sec", 5)) * 1000, self.start)

    # ---- 界面 ------------------------------------------------------------ #
    def _build(self):
        tk, ttk = self.tk, self.ttk
        style = ttk.Style()
        try:
            style.theme_use("vista")
        except Exception:
            pass
        style.configure("Big.TButton", font=("Microsoft YaHei UI", 12, "bold"), padding=8)
        style.configure("Treeview", rowheight=26, font=("Microsoft YaHei UI", 10))
        style.configure("Treeview.Heading", font=("Microsoft YaHei UI", 10, "bold"))
        style.configure("Log.TLabel", font=("Microsoft YaHei UI", 11))

        top = ttk.Frame(self.root, padding=(10, 8, 10, 4))
        top.pack(fill="x")
        self.status_var = tk.StringVar(value="空闲 —— 点击『开始执行』")
        ttk.Label(top, textvariable=self.status_var, style="Log.TLabel").pack(side="left")

        bar = ttk.Frame(self.root, padding=(10, 4))
        bar.pack(fill="x")
        self.btn_start = ttk.Button(bar, text="▶ 开始执行", style="Big.TButton", command=self.start)
        self.btn_start.pack(side="left")
        self.btn_confirm = ttk.Button(bar, text="✔ 我已点击开始", command=self.on_confirm)
        self.btn_confirm.pack(side="left", padx=6)
        self.btn_skip = ttk.Button(bar, text="⏭ 跳过当前阶段", command=self.on_skip)
        self.btn_skip.pack(side="left", padx=6)
        self.btn_stop = ttk.Button(bar, text="■ 停止", command=self.on_stop)
        self.btn_stop.pack(side="left", padx=6)
        self.btn_settings = ttk.Button(bar, text="⚙ 设置", command=self.open_settings)
        self.btn_settings.pack(side="left", padx=6)
        self.btn_cancel = ttk.Button(bar, text="取消关机", command=self.on_cancel_shutdown)
        self.btn_cancel.pack(side="right")

        mid = ttk.LabelFrame(self.root, text="阶段", padding=6)
        mid.pack(fill="x", padx=10, pady=6)
        cols = ("stage", "status", "detail")
        self.tree = ttk.Treeview(mid, columns=cols, show="headings", height=5)
        self.tree.heading("stage", text="阶段")
        self.tree.heading("status", text="状态")
        self.tree.heading("detail", text="进度")
        self.tree.column("stage", width=230, anchor="w")
        self.tree.column("status", width=90, anchor="center")
        self.tree.column("detail", width=580, anchor="w")
        self.tree.pack(fill="x", side="left", expand=True)
        sb = ttk.Scrollbar(mid, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")

        self._refresh_rows()

        low = ttk.LabelFrame(self.root, text="运行日志", padding=6)
        low.pack(fill="both", expand=True, padx=10, pady=(0, 10))
        self.log_text = tk.Text(low, wrap="none", font=("Consolas", 9), height=18,
                                background="#111418", foreground="#d6e2ea",
                                insertbackground="#d6e2ea")
        self.log_text.pack(fill="both", expand=True, side="left")
        lsb = ttk.Scrollbar(low, orient="vertical", command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=lsb.set, state="disabled")
        lsb.pack(side="right", fill="y")
        self.log_text.tag_configure("warn", foreground="#ffcb6b")
        self.log_text.tag_configure("error", foreground="#ff6b6b")
        self.log_text.tag_configure("ok", foreground="#7bd88f")

    def _refresh_rows(self):
        """按当前 self.cfg 重建主界面的阶段表（设置窗口改完阶段后调用）。"""
        for iid in list(self.rows):
            try:
                self.tree.delete(iid)
            except Exception:  # noqa: BLE001
                pass
        self.rows = []
        for i, st in enumerate(self.cfg.get("stages") or []):
            name = st.get("name") or f"阶段{i + 1}"
            mark = "" if st.get("enabled", True) else "（已禁用）"
            iid = f"s{i}"
            self.rows.append(iid)
            self.tree.insert("", "end", iid=iid, values=(f"{i + 1}. {name}{mark}", "等待", ""))

    # ---- 设置窗口 -------------------------------------------------------- #
    def open_settings(self):
        """设置菜单：每天几点跑 / 跑完之后干什么 / 要跑哪些游戏，改完写回 config.json。

        为什么做成菜单而不是让用户改 JSON：这份配置里有 3 个阶段、几十个字段，
        而常用的其实只有「几点跑」「跑完关机吗」「今天想跑哪几个游戏」。
        """
        tk, ttk = self.tk, self.ttk
        from tkinter import messagebox

        if self._auto_after_id is not None:
            # 一键日常（--auto）本来打算几秒后自己开跑；既然你点进设置，就先别跑，
            # 让你安心改完再点「▶ 开始执行」。
            try:
                self.root.after_cancel(self._auto_after_id)
            except Exception:  # noqa: BLE001
                pass
            self._auto_after_id = None
            self._append_log("已取消自动开始（你打开了设置）；改完点「▶ 开始执行」即可。")

        if self.orch and self.orch.is_alive():
            messagebox.showinfo("设置", "正在运行中，等这轮跑完再改设置。", parent=self.root)
            return

        win = tk.Toplevel(self.root)
        win.title("设置")
        win.transient(self.root)
        win.resizable(False, False)
        try:
            win.grab_set()
        except Exception:  # noqa: BLE001
            pass

        # 复制一份来改，用户点「取消」时内存里的配置不受影响
        work = json.loads(json.dumps(self.cfg, ensure_ascii=False))
        stages: list = work.setdefault("stages", [])
        sched = work.get("schedule") or {}
        done = work.get("on_all_done") or {}

        # ---------- 1. 定时运行 ----------
        f1 = ttk.LabelFrame(win, text="① 定时运行（Windows 计划任务）", padding=10)
        f1.pack(fill="x", padx=10, pady=(10, 6))
        var_on = tk.BooleanVar(value=bool(sched.get("enabled", False)))
        ttk.Checkbutton(f1, text="每天自动运行", variable=var_on).grid(row=0, column=0, sticky="w")
        ttk.Label(f1, text="时间").grid(row=0, column=1, padx=(16, 4))
        var_time = tk.StringVar(value=str(sched.get("time") or "07:30"))
        ttk.Entry(f1, textvariable=var_time, width=8,
                  font=("Consolas", 11)).grid(row=0, column=2)
        ttk.Label(f1, text="（24 小时制，如 07:30）").grid(row=0, column=3, padx=6)
        var_task = tk.StringVar()
        ttk.Label(f1, textvariable=var_task, foreground="#555").grid(
            row=1, column=0, columnspan=4, sticky="w", pady=(8, 0))

        def refresh_task():
            info = schedule_task_info()
            if not info:
                var_task.set("当前状态：计划任务「未注册」")
            else:
                nxt = f"，下次运行 {info.get('next')}" if info.get("next") else ""
                var_task.set(f"当前状态：已注册，每天 {info['time'] or '(未识别)'}"
                             f"{'' if info.get('enabled', True) else '（已禁用）'}{nxt}")

        refresh_task()

        def apply_now():
            at = var_time.get().strip()
            if not re.fullmatch(r"[0-2]?\d:[0-5]\d", at):
                messagebox.showwarning("设置", "时间格式应为 HH:MM，例如 07:30", parent=win)
                return
            at = at.zfill(5)
            var_time.set(at)
            ok, out = apply_schedule(at)
            self._append_log(("已注册计划任务：每天 " + at) if ok else ("注册计划任务失败：" + out[:300]),
                             "ok" if ok else "error")
            refresh_task()

        def remove_now():
            if not messagebox.askokcancel("设置", "删除计划任务（不再定时自动跑）？", parent=win):
                return
            ok, out = apply_schedule(None)
            var_on.set(False)
            self._append_log("已删除计划任务。" if ok else ("删除计划任务失败：" + out[:300]),
                             "ok" if ok else "error")
            refresh_task()

        btns1 = ttk.Frame(f1)
        btns1.grid(row=2, column=0, columnspan=4, sticky="w", pady=(8, 0))
        ttk.Button(btns1, text="立即写入计划任务", command=apply_now).pack(side="left")
        ttk.Button(btns1, text="删除计划任务", command=remove_now).pack(side="left", padx=8)

        # ---------- 2. 跑完之后 ----------
        f2 = ttk.LabelFrame(win, text="② 定时任务跑完之后", padding=10)
        f2.pack(fill="x", padx=10, pady=6)
        ttk.Label(f2, text="动作").grid(row=0, column=0, sticky="w")
        var_action = tk.StringVar(value=ACTION_LABELS.get(
            (done.get("action") or "none").lower(), "什么都不做"))
        ttk.Combobox(f2, textvariable=var_action, state="readonly", width=14,
                     values=[label for _, label in DONE_ACTIONS]).grid(row=0, column=1, padx=6)
        ttk.Label(f2, text="倒计时(秒)").grid(row=0, column=2, padx=(16, 4))
        var_secs = tk.StringVar(value=str(done.get("countdown_sec", 60)))
        ttk.Entry(f2, textvariable=var_secs, width=6).grid(row=0, column=3)
        var_dialog = tk.BooleanVar(value=bool(done.get("show_dialog", True)))
        ttk.Checkbutton(f2, text="先弹提示框", variable=var_dialog).grid(row=1, column=0,
                                                                        columnspan=2, sticky="w",
                                                                        pady=(8, 0))
        ttk.Label(f2, text="（倒计时期间可在主界面点『取消关机』）",
                  foreground="#555").grid(row=1, column=2, columnspan=2, sticky="w", pady=(8, 0))
        ttk.Label(f2, text="※ 手动跑（双击「一键日常」/ 界面点「开始执行」）只弹提示，不会关机；\n"
                           "   只有计划任务到点自动跑的那一轮才执行上面的动作。",
                  foreground="#a33", justify="left").grid(row=2, column=0, columnspan=4,
                                                          sticky="w", pady=(8, 0))

        # ---------- 3. 游戏阶段 ----------
        f3 = ttk.LabelFrame(win, text="③ 要跑哪些游戏（顺序 = 从上到下）", padding=10)
        f3.pack(fill="both", expand=True, padx=10, pady=6)
        tv = ttk.Treeview(f3, columns=("on", "nm"), show="headings", height=6)
        tv.heading("on", text="启用")
        tv.heading("nm", text="阶段")
        tv.column("on", width=50, anchor="center")
        tv.column("nm", width=420, anchor="w")
        tv.grid(row=0, column=0, rowspan=6, sticky="nsew")

        def refresh_stages(keep: int | None = None):
            tv.delete(*tv.get_children())
            for i, st in enumerate(stages):
                tv.insert("", "end", iid=str(i),
                          values=("☑" if st.get("enabled", True) else "☐",
                                  f"{i + 1}. {st.get('name') or '未命名'}"))
            kids = tv.get_children()
            if kids:
                idx = keep if (keep is not None and 0 <= keep < len(kids)) else 0
                tv.selection_set(kids[idx])
                tv.focus(kids[idx])

        def selected() -> int | None:
            sel = tv.selection()
            return int(sel[0]) if sel else None

        def toggle():
            i = selected()
            if i is None:
                return
            stages[i]["enabled"] = not stages[i].get("enabled", True)
            refresh_stages(i)

        def move(step: int):
            i = selected()
            if i is None:
                return
            j = i + step
            if not 0 <= j < len(stages):
                return
            stages[i], stages[j] = stages[j], stages[i]
            refresh_stages(j)

        def remove_stage():
            i = selected()
            if i is None:
                return
            name = stages[i].get("name") or f"阶段{i + 1}"
            if not messagebox.askokcancel("设置", f"从列表里删掉「{name}」？\n"
                                                 f"（只是从编排器移除，不会卸载那个工具）", parent=win):
                return
            stages.pop(i)
            refresh_stages(min(i, len(stages) - 1))

        def add_stage():
            stages.append(new_stage_template(f"新游戏{len(stages) + 1}"))
            refresh_stages(len(stages) - 1)
            messagebox.showinfo("设置", "已加入一个「新游戏」模板（默认不启用）。\n\n"
                                        "点『编辑配置文件』把它的启动命令、日志、完成标记填上，\n"
                                        "填完再回来勾选启用。字段说明见 README『怎么加一个新游戏』。",
                                parent=win)

        def restore_presets():
            """把误删的内置阶段按 `stage_presets.json` 原样加回来。"""
            missing = missing_presets(stages)
            if not missing:
                messagebox.showinfo("设置", "预设里的阶段都已经在列表里了，不用加。", parent=win)
                return
            names = "\n".join("· " + str(p.get("name")) for p in missing)
            if not messagebox.askokcancel(
                    "设置", f"按预设加回这 {len(missing)} 个阶段？\n\n{names}\n\n"
                            "（定义来自同目录的 stage_presets.json，加进来是启用状态）", parent=win):
                return
            stages.extend(missing)
            refresh_stages(len(stages) - 1)
            messagebox.showinfo("设置", f"已加回 {len(missing)} 个阶段；记得点下面的「保存」。",
                                parent=win)

        side = ttk.Frame(f3)
        side.grid(row=0, column=1, sticky="n", padx=(8, 0))
        for text, cmd in (("启用/停用", toggle), ("上移", lambda: move(-1)),
                          ("下移", lambda: move(1)), ("删除", remove_stage),
                          ("新增游戏…", add_stage),
                          ("加回预设阶段…", restore_presets)):
            ttk.Button(side, text=text, command=cmd, width=12).pack(fill="x", pady=2)
        ttk.Button(side, text="编辑配置文件…", width=12,
                   command=lambda: self._open_in_editor(self.cfg_path)).pack(fill="x", pady=(10, 2))
        ttk.Button(side, text="打开日志…", width=12,
                   command=lambda: self._open_in_editor(LOG_PATH)).pack(fill="x", pady=2)
        refresh_stages()

        # ---------- 保存 ----------
        def do_save():
            at = var_time.get().strip()
            on = bool(var_on.get())
            if on and not re.fullmatch(r"[0-2]?\d:[0-5]\d", at):
                messagebox.showwarning("设置", "时间格式应为 HH:MM，例如 07:30", parent=win)
                return
            try:
                secs = max(0, int(float(var_secs.get() or 0)))
            except Exception:  # noqa: BLE001
                messagebox.showwarning("设置", "倒计时要填数字（秒）。", parent=win)
                return
            if not any(st.get("enabled", True) for st in stages):
                if not messagebox.askokcancel("设置", "一个游戏阶段都没启用，确定保存吗？", parent=win):
                    return

            work["stages"] = stages
            work["schedule"] = {"enabled": on, "time": at.zfill(5) if at else ""}
            d = dict(work.get("on_all_done") or {})
            d["enabled"] = True
            d["action"] = LABEL_ACTIONS.get(var_action.get(), "none")
            d["countdown_sec"] = secs
            d["show_dialog"] = bool(var_dialog.get())
            work["on_all_done"] = d
            try:
                save_config(work, self.cfg_path)
            except Exception as exc:  # noqa: BLE001
                messagebox.showerror("设置", f"写配置文件失败：{exc}", parent=win)
                return

            # 定时：勾了就注册/更新时间，取消了就把任务删掉
            ok, out = apply_schedule(at.zfill(5) if on else None)
            self._append_log(
                (f"设置已保存。计划任务：每天 {at}" if on else "设置已保存。计划任务：已移除")
                if ok else f"设置已保存，但计划任务没改成功：{out[:300]}",
                "ok" if ok else "warn")

            self.cfg = load_config(self.cfg_path)
            apply_only(self.cfg, self.only)
            self._refresh_rows()
            self._append_log("设置已写入 config.json（旧文件备份为 config.json.bak）。")
            win.destroy()

        bottom = ttk.Frame(win, padding=(10, 0, 10, 10))
        bottom.pack(fill="x")
        ttk.Button(bottom, text="保存", command=do_save, style="Big.TButton").pack(side="right")
        ttk.Button(bottom, text="取消", command=win.destroy).pack(side="right", padx=8)

    def _open_in_editor(self, path: Path):
        """用系统默认程序打开文件（config.json / 日志）。"""
        try:
            os.startfile(str(path))  # type: ignore[attr-defined]
        except Exception as exc:  # noqa: BLE001
            self._append_log(f"打不开 {path}: {exc}", "warn")

    # ---- 日志 ------------------------------------------------------------ #
    def _append_log(self, text: str, level: str = "info"):
        line = f"[{now_str()}] {text}\n"
        self.log_text.configure(state="normal")
        self.log_text.insert("end", line, level if level in ("warn", "error", "ok") else "")
        # 限制长度
        if int(self.log_text.index("end-1c").split(".")[0]) > 4000:
            self.log_text.delete("1.0", "500.0")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    # ---- 事件泵 ---------------------------------------------------------- #
    def _pump(self):
        try:
            while True:
                ev = self.q.get_nowait()
                self._handle(ev)
        except queue.Empty:
            pass
        self.root.after(200, self._pump)

    def _handle(self, ev: Ev):
        if ev.kind == "log":
            self._append_log(ev.text, ev.level)
        elif ev.kind == "stage":
            iid = f"s{ev.stage}"
            if iid in self.rows:
                cur = list(self.tree.item(iid, "values"))
                cur[1] = STATUS_TEXT.get(ev.status, ev.status)
                if ev.detail:
                    cur[2] = ev.detail
                self.tree.item(iid, values=cur)
            if ev.status in ("ok", "failed", "skipped", "waiting", "wait_click",
                             "wait_game", "wait_window", "running", "settling"):
                name = self.tree.item(f"s{ev.stage}", "values")[0] if f"s{ev.stage}" in self.rows else ""
                self.status_var.set(f"{STATUS_TEXT.get(ev.status, ev.status)} —— {name} {ev.detail}".strip())
        elif ev.kind == "confirm":
            self._append_log(f"提醒：{ev.text}", "warn")
            self.root.bell()
            self.root.deiconify()
            self.root.lift()
            self.root.attributes("-topmost", True)
            self.root.after(1500, lambda: self.root.attributes("-topmost", False))
        elif ev.kind == "done":
            self.status_var.set(ev.text or "完成")
            level = "ok" if ev.success else "warn"
            self._append_log(f"结束: {ev.text}", level)
        if self.orch and self.orch.state.get("running"):
            self.btn_start.state(["disabled"])
        else:
            self.btn_start.state(["!disabled"])

    # ---- 按钮 ------------------------------------------------------------ #
    def start(self):
        if self._auto_after_id is not None:
            # 手动点了「▶ 开始执行」（或定时到点自己触发），把待触发的自动开始取消，避免跑两遍
            try:
                self.root.after_cancel(self._auto_after_id)
            except Exception:  # noqa: BLE001
                pass
            self._auto_after_id = None
        if self.orch and self.orch.is_alive():
            self._append_log("已经在运行中。", "warn")
            return
        try:
            self.cfg = json.loads(self.cfg_path.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            self._append_log(f"读取配置失败，沿用内存配置: {exc}", "warn")
        apply_only(self.cfg, self.only)
        self.q = queue.Queue()
        self.orch = Orchestrator(self.cfg, self.q, from_task=self.from_task)
        self.orch.start()
        self.status_var.set("运行中…")

    def on_confirm(self):
        if self.orch:
            self.orch.request_confirm()
            self._append_log("已发送『点击开始』确认。")

    def on_skip(self):
        if self.orch:
            self.orch.request_skip()
            self._append_log("已请求跳过当前阶段。", "warn")

    def on_stop(self):
        if self.orch:
            self.orch.request_stop()
            self._append_log("已请求停止。", "warn")

    def on_cancel_shutdown(self):
        self._append_log(abort_shutdown() or "没有待执行的关机。", "warn")
        if self.orch:
            self.orch.request_stop()

    def on_close(self):
        if self.orch and self.orch.is_alive():
            from tkinter import messagebox
            if not messagebox.askokcancel("仍在运行", "编排正在进行，确定要退出吗？\n"
                                                     "（退出不会自动关闭已启动的工具）"):
                return
            self.orch.request_stop()
        self.root.destroy()

    def run(self):
        self.root.mainloop()


# --------------------------------------------------------------------------- #
# 入口
# --------------------------------------------------------------------------- #
def default_config() -> dict:
    """找不到 config.json 时的内置默认配置。"""
    return {
        "title": "游戏日常编排器 —— ok-nte → 绝区零 → 终末地",
        "window_size": "980x680",
        "auto_start_delay_sec": 5,
        "schedule": {"enabled": False, "time": "07:30"},
        "updates": {"enabled": True, "apply": True},
        "stages": [],
        "on_all_done": {"enabled": True, "action": "shutdown", "countdown_sec": 60,
                        "show_dialog": True},
    }


def load_config(path: Path) -> dict:
    if not path.is_file():
        return default_config()
    text = path.read_text(encoding="utf-8-sig")
    return json.loads(text)


def apply_only(cfg: dict, only: int) -> None:
    """`--only N`：只保留第 N 个阶段，并关掉收尾的弹窗/关机（单独实测某个阶段用）。

    注意：界面每次点「开始执行」都会重新从磁盘读 config.json（为了改完不用重启），
    所以这个过滤必须在读完配置之后再套一次，否则会被文件内容覆盖掉。
    """
    if not only:
        return
    stages = cfg.get("stages") or []
    if not 1 <= only <= len(stages):
        return
    for i, st in enumerate(stages):
        st["enabled"] = (i == only - 1)
    done_cfg = dict(cfg.get("on_all_done") or {})
    done_cfg["enabled"] = False
    cfg["on_all_done"] = done_cfg


def main() -> int:
    _force_utf8_console()
    try:  # 控制台/管道编码统一为 UTF-8，避免中文乱码
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    ap = argparse.ArgumentParser(description="三个游戏日常脚本的串行编排器")
    ap.add_argument("--config", default=str(SCRIPT_DIR / "config.json"))
    ap.add_argument("--auto", action="store_true", help="启动后自动开始（无人值守）")
    ap.add_argument("--check", action="store_true", help="只校验配置并打印阶段概览")
    ap.add_argument("--only", type=int, default=0,
                    help="只跑第 N 个阶段（1 起算，用于单独实测；同时关闭收尾的关机/弹窗）")
    ap.add_argument("--from-task", dest="from_task", action="store_true", default=None,
                    help="这一轮是计划任务到点自动拉起的：跑完才执行『跑完之后』里的关机/休眠。"
                         "不带这个参数时会自动判断父进程是不是计划任务宿主；"
                         "人手动跑（双击快捷方式 / 点开始）一律不碰电源，只弹提示")
    ap.add_argument("--manual", action="store_true",
                    help="明确声明这一轮是人手点的（计划任务里用它来覆盖父进程判断）：跑完绝不碰电源")
    ap.add_argument("--update-only", action="store_true",
                    help="只把三个工具升到最新，然后退出（不开界面、不跑日常）")
    # 只给 _elevate_self() 和外部启动器用：写进 argparse 是为了「透传了这个参数也不报错」
    ap.add_argument("--no-elevate", dest="no_elevate", action="store_true",
                    help="不要自提权（调试用；提权逻辑本身自己会看这个开关）")
    args = ap.parse_args()
    if args.manual:
        args.from_task = False
    elif args.from_task is None:  # 没显式指定 → 看是谁拉起我的
        args.from_task = called_by_task_scheduler()

    cfg_path = Path(args.config).resolve()
    try:
        cfg = load_config(cfg_path)
    except Exception as exc:  # noqa: BLE001
        print(f"配置解析失败: {exc}")
        return 2
    stages = cfg.get("stages") or []
    if not stages:
        print(f"配置里没有 stages，或配置文件不存在: {cfg_path}")
        return 2

    if args.only:
        if not 1 <= args.only <= len(stages):
            print(f"--only 只能是 1..{len(stages)}")
            return 2
        apply_only(cfg, args.only)
        print(f"[测试模式] 只跑阶段 {args.only}，不弹窗、不关机。")

    if args.check:
        print(f"配置: {cfg_path}")
        print(f"管理员: {IS_ADMIN}")
        print(f"来源: {'计划任务（跑完可执行关机/休眠）' if args.from_task else '手动（跑完不碰电源）'}"
              f"   父进程={_parent_process_name() or '?'}")
        _upd = update_settings(cfg)
        if _upd.get("enabled", True):
            print("更新: 开跑前"
                  + ("自动把三个工具升到最新" if _upd.get("apply", True) else "只报告有新版，不安装")
                  + f"（最多占 {_upd.get('total_timeout_sec') or 1800} 秒；MaaEnd 只查不装）")
        else:
            print("更新: 已关闭（updates.enabled=false，开跑前不检查也不升级）")
        for i, st in enumerate(stages):
            argv = stage_argv(st)
            exists = "OK " if (argv and Path(argv[0]).exists()) else "-- "
            print(f"{i + 1}. [{exists}] {st.get('name')}"
                  f"{'' if st.get('enabled', True) else '  (已禁用)'}")
            pl = st.get("pre_launch") or {}
            if pl.get("cmd"):
                print(f"     预启动: {' '.join(str(a) for a in pl['cmd'])}")
            print(f"     启动: {' '.join(argv) if argv else '(不启动进程，仅监测日志)'}")
            print(f"     日志: {st.get('log_file') or (Path(st.get('log_dir', '')) / (st.get('log_glob') or ''))}")
            print(f"     完成标记: {(st.get('success_patterns') or ['(无)'])[0]}")
            print(f"     超时: {st.get('timeout_sec')}s  手动点击: "
                  f"{'是' if (st.get('manual_start') or {}).get('enabled') else '否'}")
        return 0

    if args.update_only:
        # 单独把更新流程跑一遍（装完新版再开界面/再去跑日常）。
        def _say(text: str, level: str = "info") -> None:
            print(f"[{level}] {text}")

        upd = update_settings(cfg)
        if upd.get("enabled", True) and upd.get("apply", True):
            print("开始升级三个工具…")
            ok = apply_updates(cfg, _say, force=True)
        else:
            print("配置里没开自动安装（updates.apply=false），只做检查：")
            for line in check_updates(cfg):
                _say(line)
            ok = True
        print("更新流程结束：" + ("全部就绪" if ok else "有工具没更上（见上面日志）"))
        return 0 if ok else 1

    ok_lock, why = acquire_single_instance()
    if not ok_lock:
        msg = (f"{why}。\n\n"
               "为避免两个实例同时驱动游戏脚本、最后各自排一个关机倒计时，这次不启动。\n"
               "如果确认那个进程已经卡死/不在了，删掉下面这个锁文件再试：\n"
               f"{LOCK_PATH}")
        print(msg)
        _file_log("拒绝启动：" + msg.replace("\n", " "), "warn")
        try:
            import tkinter.messagebox as mb  # noqa: PLC0415
            mb.showwarning("游戏日常编排器", msg)
        except Exception:  # noqa: BLE001
            pass
        return 4
    atexit.register(release_single_instance)

    try:
        app = App(cfg, cfg_path, auto=args.auto, only=args.only, from_task=args.from_task)
    except Exception as exc:  # noqa: BLE001
        print(f"界面启动失败: {exc}\n{traceback.format_exc()}")
        return 3
    app.run()
    return 0


def _elevate_self() -> bool:
    """非管理员时用 ShellExecuteW "runas" 把自己重新拉起，返回 True 表示已转交。

    为什么放在主程序里而不是只靠 .bat/.ps1：实测这台机器上「以管理员身份运行」
    那条链路（bat 里 powershell -Command "Start-Process ... -Verb RunAs"）会因为
    两层引号被拆坏而静默失败 —— 没有任何报错，只是什么都没发生。直接双击 .pyw
    时自己提权，反而少一层外壳、更稳。
    """
    exe = sys.executable
    if not exe.lower().endswith(".exe"):
        return False                      # 嵌入式 python 之类，没法接管
    argv = sys.argv[1:]
    if "--no-elevate" in argv:
        return False
    # 只看配置、不开界面，没必要弹 UAC
    if "--check" in argv:
        return False
    # 注意：--auto（一键日常）也要提权。计划任务是以最高权限跑的，那一步 IS_ADMIN 已经是
    # True、走不到这里；但用户手动双击『一键日常』快捷方式时，如果那个快捷方式丢了
    # 「以管理员身份运行」标志，不提权的后果是 MaaEnd 直接拉不起来（注册表里带 RUNASADMIN）。
    params = " ".join(f'"{a}"' for a in [str(Path(__file__).resolve())] + argv)
    try:
        rc = ctypes.windll.shell32.ShellExecuteW(
            None, "runas", exe, params, str(SCRIPT_DIR), 1)
    except Exception:  # noqa: BLE001
        return False
    return int(rc) > 32                   # >32 成功；5 = 用户在 UAC 点了「否」


if __name__ == "__main__":
    if not IS_ADMIN and _elevate_self():
        sys.exit(0)
    sys.exit(main())
