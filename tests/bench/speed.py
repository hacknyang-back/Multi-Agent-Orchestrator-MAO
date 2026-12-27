"""같은 목표를 한 줄로 할 때와 나눠 할 때의 시간. 모의 워커가 일마다 정해진 시간을 생각한다. 공급자 호출 0회.

실제 모델의 빠르기가 아니다. 나누고 합치는 데 드는 품과, 함께 돌려 줄어드는 시간의 비율만 말해 준다.
사용: .venv/bin/python tests/bench/speed.py [--think 20] [--json 파일]
"""
import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ap = argparse.ArgumentParser()
ap.add_argument("--think", type=float, default=20, help="일 하나를 생각하는 시간(초)")
ap.add_argument("--json")
a = ap.parse_args()
ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tests"), str(ROOT)]
os.chdir(ROOT)
from conftest import Server  # noqa: E402

KEYS = "abcd"
SHAPES = {"일 4개, 서로 안 기다림": {k: [] for k in KEYS}, "일 4개, 둘씩 두 단계": {"a": [], "b": [], "c": ["a"], "d": ["b"]}, "일 1개(작은 일)": {"a": []}}


def measure(after, split, parts) -> dict:
    with tempfile.TemporaryDirectory(prefix="hn-speed-") as tmp:
        tmp = Path(tmp)
        repo = tmp / "app"
        plan = [{"id": k, "what": f"{k} 만들기", "paths": [f"{k}.py"], "done": f"{k}가 있다", "after": after[k], "check": [f"tests/test_{k}.py"]} for k in after]
        work = {k: [["sleep", str(a.think)], ["write", f"{k}.py", f"{k} = 1\n"]] for k in after}
        done = ["done", "끝"]
        files = {".gitignore": "__pycache__/\n", ".mock.json": json.dumps({"design": [[["done", json.dumps({"items": plan}) if split else "계획"]]], "fix": [[done]],
                                                                           "implement": [[*(x for k in after for x in work[k]), done]], "items": {k: [[*work[k], done]] for k in after}}),
                 **{f"tests/test_{k}.py": f"def test_{k}():\n    import sys\n    sys.path.insert(0, '.')\n    import {k}\n    assert {k}.{k} == 1\n" for k in after}}
        for n, t in files.items():
            (repo / n).parent.mkdir(parents=True, exist_ok=True)
            (repo / n).write_text(t)
        for c in (["init", "-q", "-b", "main"], ["add", "-A"], ["-c", "user.name=t", "-c", "user.email=t@localhost", "commit", "-qm", "시작"]):
            subprocess.run(["git", *c], cwd=repo, check=True)
        s = Server(tmp, scenario="script", HN_PARTS=str(parts), HN_STEP_TIMEOUT="600")
        try:
            with open(tmp / "targets.toml", "a") as f:
                f.write(f'\n[app]\nrepo = "{repo}"\nprotected = ["tests/", ".mock.json"]\ntest_cmd = ["python", "-m", "pytest", "-q", "-p", "no:cacheprovider"]\n')
            t0, top = time.time(), 0
            tid = s.post("/tasks", 201, target="app", task="모두 만들어라", split=split)["id"]
            while (t := s.get(f"/tasks/{tid}"))["state"] not in ("succeeded", "failed", "stopped", "cancelled"):
                top = max(top, sum(i["state"] in ("running", "asking") for i in (t["goal"] or {}).get("items", [])))
                for x in s.get("/board")["open"]:
                    for p in x["asks"]:
                        s.http.post(f"/approvals/{p['id']}/approve")
                time.sleep(.1)
            assert t["state"] == "succeeded", (t["state"], t["reason"], t["last_error"])
            return {"초": round(time.time() - t0, 1), "함께": top}
        finally:
            s.stop()


out = {}
for name, after in SHAPES.items():
    out[name] = {"한 줄": measure(after, False, 1), **({f"나눠서, 함께 {n}개까지": measure(after, True, n) for n in (1, 2, 4)} if len(after) > 1 else {"나누기 켬": measure(after, True, 2)})}
    print(name, json.dumps(out[name], ensure_ascii=False), flush=True)
if a.json:
    Path(a.json).write_text(json.dumps({"think": a.think, **out}, ensure_ascii=False, indent=1))
