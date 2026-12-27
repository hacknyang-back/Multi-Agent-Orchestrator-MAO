"""서버와 고양이 사무실이 드는 값을 잰다: 시작 시간, 메모리, CPU, 받는 용량. 모의 워커만 쓴다(공급자 호출 0회).

사용: .venv/bin/python tests/bench/cost.py [--root <다른 판의 폴더>] [--secs 20] [--json 파일]
--root에 옛 판의 폴더를 주면 그 판을 같은 자로 잰다. CPU는 프로세스 나무 전체의 시간을 벽시계로 나눈 값이다(100% = 코어 하나).
"""
import argparse
import atexit
import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

ap = argparse.ArgumentParser()
ap.add_argument("--root", default=str(Path(__file__).resolve().parents[2]))
ap.add_argument("--secs", type=float, default=20)
ap.add_argument("--width", type=int, default=1440)
ap.add_argument("--scale", type=float, default=1)
ap.add_argument("--json")
a = ap.parse_args()
ROOT = Path(a.root).resolve()
sys.path[:0] = [str(ROOT / "tests"), str(ROOT)]
os.chdir(ROOT)

import browser  # noqa: E402
from conftest import Server  # noqa: E402

TICK = os.sysconf("SC_CLK_TCK")


def tree(pid):
    """이 프로세스와 그 자손 전부."""
    kids, out = {}, []
    for p in Path("/proc").iterdir():
        if p.name.isdigit():
            try:
                kids.setdefault(int((p / "stat").read_text().rpartition(")")[2].split()[1]), []).append(int(p.name))
            except (OSError, IndexError):
                pass
    todo = [pid]
    while todo:
        out.append(p := todo.pop())
        todo += kids.get(p, [])
    return out


def cpu(pids):
    t = 0
    for p in pids:
        try:
            f = Path(f"/proc/{p}/stat").read_text().rpartition(")")[2].split()
            t += int(f[11]) + int(f[12])
        except (OSError, IndexError):
            pass
    return t / TICK


def rss(pids):
    """공유한 쪽은 나눠 센 메모리(PSS), MB."""
    t = 0
    for p in pids:
        try:
            t += next(int(x.split()[1]) for x in Path(f"/proc/{p}/smaps_rollup").read_text().splitlines() if x.startswith("Pss:"))
        except (OSError, StopIteration):
            pass
    return round(t / 1024, 1)


def share(pid, secs):
    before, t0 = cpu(tree(pid)), time.time()
    time.sleep(secs)
    return round(100 * (cpu(tree(pid)) - before) / (time.time() - t0), 1)


def link(s):
    r = s.post("/web/links", 201)
    return f"{r['url']}#code={r['code']}"


out = {"판": ROOT.name}
tmp = Path(tempfile.mkdtemp(prefix="hn-cost-"))
t0 = time.time()
s = Server(tmp)
atexit.register(lambda: s.stop())
s.http.get("/board").raise_for_status()
s.stop()
times = []
for _ in range(5):
    t0 = time.time()
    s.start()
    s.http.get("/board").raise_for_status()
    times.append(time.time() - t0)
    s.stop()
s.start()
time.sleep(2)
out["시작(초, 다섯 번의 가운데)"] = round(sorted(times)[2], 2)
out["서버 메모리(MB)"] = rss([s.proc.pid])
out["서버 CPU 쉼(%)"] = share(s.proc.pid, 5)

b = browser.Browser()
atexit.register(lambda: b.proc.poll() is None and b.proc.kill())
p = b.page(width=a.width)
p.cmd("Emulation.setDeviceMetricsOverride", width=a.width, height=900, deviceScaleFactor=a.scale, mobile=False)
p.goto(link(s))
p.see("프로젝트")


def bytes_since(n):
    return sum(m["params"]["encodedDataLength"] for m in b.log[n:] if m.get("method") == "Network.loadingFinished")


ready = "(document.querySelector('.stage canvas')?.paint?.frames ?? 0) > 3"
n = len(b.log)
p.js("location.hash = '#/office'")
p.until(ready)
p.js("1")
out["사무실 처음 받는 용량(KB)"] = round(bytes_since(n) / 1024)
p.js("location.hash = '#/'")
p.see("프로젝트")
n = len(b.log)
p.cmd("Page.reload")
p.see("프로젝트")
p.js("location.hash = '#/office'")
p.until(ready)
p.js("1")
out["다시 열 때 받는 용량(KB)"] = round(bytes_since(n) / 1024)
time.sleep(3)


def frames():
    return p.js("document.querySelector('.stage canvas').paint.frames")


def look(name):
    f0, t0 = frames(), time.time()
    n = max(1, round(a.secs / 15))  # 브라우저와 오래 말하지 않으면 연결이 끊긴다. 나눠 재고 평균한다
    parts = [(share(b.proc.pid, a.secs / n), p.js("1"))[0] for _ in range(n)]
    out[f"사무실 CPU {name}(%)"] = round(sum(parts) / n, 1)
    out[f"초당 그림 {name}"] = round((frames() - f0) / (time.time() - t0), 1)


look("쉼")
stop = threading.Event()


def person():
    """승인을 잠깐 고민하고 누르는 사람. 작업이 끝나면 새로 맡긴다."""
    import httpx
    c = httpx.Client(base_url=s.http.base_url, headers=s.http.headers, timeout=30)
    while not stop.is_set():
        tid = c.post("/tasks", json={"target": "demo", "task": "slugify를 추가하라."}).json()["id"]
        while not stop.is_set():
            t = c.get(f"/tasks/{tid}").json()
            if t["state"] in ("succeeded", "failed", "cancelled"):
                break
            for x in t["pending_approvals"]:
                time.sleep(2)
                c.post(f"/approvals/{x['id']}/approve")
            time.sleep(.3)


th = threading.Thread(target=person, daemon=True)
th.start()
time.sleep(3)
look("일하는 중")
out["서버 메모리 일하는 중(MB)"] = rss([s.proc.pid])
p.cmd("HeapProfiler.collectGarbage")
out["사무실 JS 메모리(MB)"] = round(p.cmd("Runtime.getHeapUsage")["usedSize"] / 2**20, 1)
out["브라우저 메모리(MB)"] = rss(tree(b.proc.pid))
stop.set()
th.join()
p.js("location.hash = '#/'")
p.see("프로젝트")
time.sleep(1)
out["첫 화면 CPU(%)"] = share(b.proc.pid, 5)
b.close()
s.stop()
print(json.dumps(out, ensure_ascii=False, indent=1))
if a.json:
    Path(a.json).write_text(json.dumps(out, ensure_ascii=False, indent=1))
