# -*- coding: utf-8 -*-
"""打印当前所有可见窗口的「窗口标题 / 窗口类名 / 进程名」，用来核对 game_gate 的检测条件。

用法：
    python list_windows.py            # 打印一次
    python list_windows.py 30         # 每 3 秒打印一次，共 30 秒（方便你切到游戏窗口再看）
    python list_windows.py 30 --filter Endfield,绝区零,异环,NTE
"""
import ctypes
import os
import sys
import time

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


def pid_of(hwnd: int) -> int:
    pid = ctypes.c_ulong()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return int(pid.value)


def proc_name(pid: int) -> str:
    kernel32.OpenProcess.restype = ctypes.c_void_p
    h = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = ctypes.c_uint(1024)
        if kernel32.QueryFullProcessImageNameW(ctypes.c_void_p(h), 0, buf, ctypes.byref(size)):
            return os.path.basename(buf.value)
    finally:
        kernel32.CloseHandle(ctypes.c_void_p(h))
    return ""


def snap() -> list[tuple[str, str, str]]:
    out: list[tuple[str, str, str]] = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    def cb(hwnd, _lp):
        if not user32.IsWindowVisible(hwnd):
            return True
        ln = user32.GetWindowTextLengthW(hwnd)
        t = ctypes.create_unicode_buffer(ln + 1)
        user32.GetWindowTextW(hwnd, t, ln + 1)
        c = ctypes.create_unicode_buffer(256)
        user32.GetClassNameW(hwnd, c, 256)
        if t.value.strip():
            pid = pid_of(hwnd)
            out.append((t.value, c.value, f"{proc_name(pid)} (pid={pid})"))
        return True

    user32.EnumWindows(cb, 0)
    return out


def main() -> None:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    secs = int(args[0]) if args else 0
    filt = []
    for a in sys.argv[1:]:
        if a.startswith("--filter"):
            filt = [x.strip().lower() for x in a.split("=", 1)[-1].split(",") if x.strip()]

    def show():
        rows = snap()
        if filt:
            rows = [r for r in rows if any(f in (r[0] + r[1] + r[2]).lower() for f in filt)]
        print("=" * 100)
        print(f"{'窗口标题':<52} {'窗口类名':<28} 进程")
        print("-" * 100)
        for t, c, p in sorted(rows):
            print(f"{t[:50]:<52} {c[:26]:<28} {p}")
        if not rows:
            print("(没有可见窗口 / 全被过滤掉了)")
        print()

    if secs <= 0:
        show()
        return
    end = time.time() + secs
    while time.time() < end:
        show()
        time.sleep(3)


if __name__ == "__main__":
    main()
