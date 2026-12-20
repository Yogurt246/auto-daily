# -*- coding: utf-8 -*-
"""
以管理员运行.pyw —— 双击这个就行（.pyw 不带黑框）

它做两件事：
  1. 找一个带 tkinter 的 Python（优先同目录的 python_path.txt）
  2. 如果不是管理员，弹一次 UAC 把自己重新拉起，然后启动 auto_daily.py

为什么要专门有这个文件：在这台机器上实测「bat → powershell Start-Process -Verb RunAs」
那条链路会因为两层引号被拆坏而静默失败（没报错，纯粹什么都不发生）。.pyw 由
pythonw.exe 直接执行，自己提权，少一层外壳。

命令行同样可用：
    pythonw 以管理员运行.pyw --check
    pythonw 以管理员运行.pyw --auto
"""
import ctypes
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
MAIN = HERE / "auto_daily.py"


def is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def candidate_pythons():
    """按优先级给出候选解释器；只返回真实存在的 .exe 路径。"""
    out = []
    txt = HERE / "python_path.txt"
    if txt.is_file():
        try:
            p = txt.read_text(encoding="utf-8", errors="ignore").strip().strip('"')
            if p:
                out.append(p)
        except Exception:
            pass
    # ok-nte 自带的 3.12（本机上已验证带 tkinter）
    out.append(r"F:\Tools\ok-nte\data\apps\ok-nte\python\python.exe")
    # 其余系统的 python
    for name in ("python.exe", "python3.exe"):
        for d in os.environ.get("PATH", "").split(os.pathsep):
            if d:
                out.append(str(Path(d) / name))
    out.append(sys.executable)                     # 兜底：当前解释器自己
    seen, uniq = set(), []
    for p in out:
        try:
            key = str(Path(p)).lower()
        except Exception:
            continue
        if key in seen:
            continue
        seen.add(key)
        if key.endswith(".exe") and Path(p).is_file():
            uniq.append(str(Path(p)))
    return uniq


def usable(py: str) -> bool:
    """这个解释器能用的最低标准：有 tkinter，且是同目录那套 ok-nte python 也行。"""
    try:
        r = subprocess.run(
            [py, "-c", "import tkinter,sys;sys.exit(0 if tkinter.TkVersion>=8.5 else 3)"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=25,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return r.returncode == 0
    except Exception:
        return False


def relaunch_as_admin(args):
    exe = resolve_exe_for_console(args)
    params = " ".join('"%s"' % a for a in [str(Path(__file__).resolve())] + args)
    try:
        rc = ctypes.windll.shell32.ShellExecuteW(None, "runas", exe, params, str(HERE), 1)
    except Exception:
        return False
    return int(rc) > 32


def resolve_exe_for_console(args):
    """--check 这类要看输出，得用带控制台的 python.exe；开界面时用 pythonw.exe 不留黑框。"""
    want_console = any(a in ("--check", "--version", "-h", "--help") for a in args)
    exe = sys.executable
    if not exe.lower().endswith(".exe"):
        return exe
    for lib in (("python.exe", "pythonw.exe") if want_console else ("pythonw.exe", "python.exe")):
        cand = Path(exe).with_name(lib)
        if cand.is_file():
            return str(cand)
    return exe


def run_and_show(py, args):
    """跑主程序。没控制台时（pythonw 双击场景）不让输出凭空消失。"""
    has_console = sys.stdout is not None
    if not args or has_console:
        return subprocess.Popen([py, str(MAIN)] + args, cwd=str(HERE)).wait()
    # --check 这类只看输出的调用：存成文件再打开，否则双击后什么都看不到
    out_file = HERE / "_check_output.txt"
    with open(out_file, "w", encoding="utf-8") as fh:
        rc = subprocess.call([py, str(MAIN)] + args, cwd=str(HERE), stdout=fh, stderr=fh)
    try:
        os.startfile(str(out_file))          # noqa: S606  (Windows 专用)
    except Exception:
        pass
    return rc


def main() -> int:
    args = sys.argv[1:]
    no_elev = ("--no-elevate" in args) or ("--check" in args) or ("--auto" in args)
    if not is_admin() and not no_elev:
        if relaunch_as_admin(args):
            return 0
        print("[警告] 没有拿到管理员权限，继续以普通权限启动，游戏窗口/关机可能失败。")
    py = next((p for p in candidate_pythons() if usable(p)), None)
    if py is None:
        msg = ("找不到可用的 Python（需要带 tkinter 的 3.10+）。\n"
               "把 python.exe 的完整路径写进：\n" + str(HERE / "python_path.txt"))
        print(msg)
        try:
            ctypes.windll.user32.MessageBoxW(None, msg, "游戏日常编排器", 0x10)
        except Exception:
            pass
        return 2
    return run_and_show(py, args)


if __name__ == "__main__":
    sys.exit(main())
