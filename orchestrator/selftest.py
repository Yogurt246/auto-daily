# -*- coding: utf-8 -*-
"""端到端自测：用无害的假阶段（写临时日志）验证编排器的启动/标记检测/推进/收尾。

不启动任何游戏或工具，不动电源。
"""
import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PY = Path(r"F:\Tools\ok-nte\data\apps\ok-nte\python\python.exe")

# 阶段日志里有 ✅ ⚠️ 等字符，控制台默认 GBK 时会 UnicodeEncodeError
for _name in ("stdout", "stderr"):
    _s = getattr(sys, _name, None)
    if _s is not None:
        try:
            _s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

WORK = ROOT / "_selftest"
WORK.mkdir(exist_ok=True)
LOG = WORK / "fake.log"

LOG.write_text("", encoding="utf-8")

APPENDER = WORK / "appender.py"
APPENDER.write_text(
    "import sys, time\n"
    "p = sys.argv[1]; marker = sys.argv[2]\n"
    "for i in range(3):\n"
    "    with open(p, 'a', encoding='utf-8') as f:\n"
    "        f.write(f'2026-01-01 00:00:0{i},000 INFO TaskExecutor 日常任务进行中 {i}\\n')\n"
    "    time.sleep(1)\n"
    "with open(p, 'a', encoding='utf-8') as f:\n"
    "    f.write(marker + '\\n')\n",
    encoding="utf-8",
)

cfg = {
    "title": "自测",
    "stages": [
        {
            "name": "假阶段A（自动完成）",
            "path": str(PY),
            "args": [str(APPENDER), str(LOG), "状态: ✅ 执行完成 结束执行日常任务"],
            "cwd": str(WORK),
            "log_file": str(LOG),
            "success_patterns": ["结束执行日常任务"],
            "failure_patterns": ["状态:\\s*⚠️"],
            "timeout_sec": 60,
            "idle_timeout_sec": 30,
            "poll_sec": 1,
            "pause_on_failure": False,
            "close_processes": [],
        },
        {
            "name": "假阶段B（先失败再继续）",
            "path": str(PY),
            "args": [str(APPENDER), str(LOG), "错误：什么都没干"],
            "cwd": str(WORK),
            "log_file": str(LOG),
            "success_patterns": ["这个标记永远不会出现"],
            "failure_patterns": [],
            "timeout_sec": 6,
            "idle_timeout_sec": 0,
            "poll_sec": 1,
            "pause_on_failure": False,
            "close_processes": [],
        },
        {
            "name": "假阶段C（禁用）",
            "enabled": False,
            "path": "",
        },
    ],
    "on_all_done": {"enabled": True, "action": "none", "show_dialog": False, "countdown_sec": 0},
}
cfg_path = WORK / "test_config.json"
cfg_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")

sys.path.insert(0, str(ROOT))
import auto_daily as ad  # noqa: E402

q = ad.queue.Queue()
orch = ad.Orchestrator(cfg, q)
orch.start()

events = []
deadline = time.time() + 90
while time.time() < deadline:
    try:
        ev = q.get(timeout=1)
    except ad.queue.Empty:
        if not orch.is_alive():
            break
        continue
    events.append(ev)
    if ev.kind == "done":
        break

orch.join(timeout=10)
print("=" * 70)
for ev in events:
    if ev.kind == "log":
        print(f"[{ev.level:5}] {ev.text}")
    elif ev.kind == "stage":
        print(f"  <stage {ev.stage} -> {ev.status} {ev.detail}>")
    else:
        print(f"  <{ev.kind}: {ev.text} success={ev.success}>")

statuses = [ev.status for ev in events if ev.kind == "stage"]
ok_a = "ok" in statuses
failed_b = "failed" in statuses
skipped_c = "skipped" in statuses
done = any(ev.kind == "done" for ev in events)

print("=" * 70)
print(f"阶段A完成标记识别: {ok_a}")
print(f"阶段B超时判失败 : {failed_b}")
print(f"阶段C禁用跳过   : {skipped_c}")
print(f"收尾事件产生    : {done}")
print(f"结论: {'通过' if all([ok_a, failed_b, skipped_c, done]) else '失败'}")

# 顺带验证工具函数
print(f"window_found('','不存在窗口xyz') = {ad.window_found('', '不存在窗口xyz')}")
print(f"process_running('explorer.exe')   = {ad.process_running('explorer.exe')}")
print(f"process_running('nope_xyz.exe')   = {ad.process_running('nope_xyz.exe')}")

# 验证系列日志读取器不会误读旧标记
LOG2 = WORK / "stale.log"
LOG2.write_text("旧的完成标记 结束执行日常任务\n", encoding="utf-8")
s = ad.Series()
s.snapshot({"log_file": str(LOG2)})
print("旧标记不被误判:", s.scan({"log_file": str(LOG2), "success_patterns": ["结束执行日常任务"]}, {})[0] == "wait")
subprocess.run([str(PY), str(APPENDER), str(LOG2), "结束执行日常任务"], capture_output=True)
print("新标记能被识别:", s.scan({"log_file": str(LOG2), "success_patterns": ["结束执行日常任务"]}, {})[0] == "ok")
