"""깨 보기: 나눠 맡은 목표를 돌리면서 고장을 둘 이상 겹쳐 무작위로 낸다. 공급자 호출 0회.

고장
  kill     서버를 SIGKILL로 죽이고 다시 켠다
  worker   도는 샌드박스 하나의 프로세스를 모두 죽인다
  disk     자료와 저장소가 있는 파일 시스템을 진짜로 가득 채웠다가 비운다(sudo 없이 이름공간 안의 작은 tmpfs)
  limit    워커가 사용 한도에 닿는다
  cancel   사람이 목표를 취소한다

지켜야 하는 것. 제품 코드를 부르지 않고 git과 원장 파일을 직접 읽어 확인한다
  1. 취소하지 않은 목표는 고장이 그치면 끝까지 가고, 맡긴 일이 하나도 빠지지 않는다
  2. 한 번 끝났다고 한 일은 다시 하지도, 잃지도 않는다
  3. 최종 커밋에는 승인한 내용만 있고, 커밋과 태그는 한 번만 생긴다. 취소한 목표는 아무것도 남기지 않는다
  4. 기록의 번호에 빈 곳이 없고, 정산하지 않은 호출과 떠도는 샌드박스가 없다
  5. 도는 것이 없으면서 '실행 중'이라고 하지 않는다

사용: .venv/bin/python tests/bench/chaos.py [--runs 40] [--seed 1] [--root 다른 판] [--json 파일]
"""
import argparse
import json
import os
import random
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path

ap = argparse.ArgumentParser()
ap.add_argument("--runs", type=int, default=40)
ap.add_argument("--seed", type=int, default=1)
ap.add_argument("--first", type=int, default=0, help="이 번호부터(하나만 다시 돌려 볼 때)")
ap.add_argument("--root", default=str(Path(__file__).resolve().parents[2]))
ap.add_argument("--stop-at-first", action="store_true", help="어긴 것이 나오면 바로 그친다")
ap.add_argument("--json")
ap.add_argument("--inside", help=argparse.SUPPRESS)
a = ap.parse_args()
ROOT = Path(a.root).resolve()
MB = 48

if not a.inside:  # 작은 파일 시스템은 이 프로세스에만 보인다. 권한은 마운트에만 쓰고 버린다
    box = tempfile.mkdtemp(prefix="hn-chaos-")
    inner = " ".join([f"mount -t tmpfs -o size={MB}m none {box} &&", "exec setpriv --ambient-caps=-all --inh-caps=-all", sys.executable, *(f"'{x}'" for x in sys.argv), "--inside", box])
    try:
        sys.exit(subprocess.run(["unshare", "--user", f"--map-user={os.getuid()}", f"--map-group={os.getgid()}", "--mount", "--keep-caps", "bash", "-c", inner]).returncode)
    finally:
        os.rmdir(box)

sys.path[:0] = [str(ROOT / "tests"), str(ROOT)]
os.chdir(ROOT)
from conftest import Server  # noqa: E402

BOX, TEST = Path(a.inside), '["python", "-m", "pytest", "-q", "-p", "no:cacheprovider"]'


def git(repo, *args):
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True).stdout.strip()


def goal(rnd):
    """일 셋이나 넷. 앞의 일을 불러 쓰므로 하나라도 빠지면 시험이 깨진다."""
    keys, items, total = [f"m{i}" for i in range(rnd.randint(3, 4))], {}, {}
    for i, k in enumerate(keys):
        after = [d for d in keys[:i] if rnd.random() < .4][:2]
        add = rnd.randint(1, 90)
        total[k] = add + sum(total[d] for d in after)
        text = "\n".join([*(f"from app.{d} import value as {d}_value" for d in after), "", "", "def value():", f"    return {' + '.join([str(add), *(f'{d}_value()' for d in after)])}", ""])
        items[k] = {"after": after, "text": text, "nap": round(rnd.uniform(.5, 4), 1), "limit": None}
    return items, total


def plant(items, total, repo):
    files = {".gitignore": "__pycache__/\n", "pyproject.toml": '[tool.pytest.ini_options]\npythonpath = ["src"]\n', "src/app/__init__.py": ""}
    plan, acts = [], {}
    for k, i in items.items():
        files[f"tests/test_{k}.py"] = f"def test_{k}():\n    from app.{k} import value\n    assert value() == {total[k]}\n"
        plan.append({"id": k, "what": f"{k} 만들기", "paths": [f"src/app/{k}.py"], "done": f"value()가 {total[k]}이다", "after": i["after"], "check": [f"tests/test_{k}.py"]})
        acts[k] = [[*([["limit", str(i["limit"])]] if i["limit"] else []), ["sleep", str(i["nap"])], ["write", f"src/app/{k}.py", i["text"]], ["done", "다 했습니다"]]]
    files[".mock.json"] = json.dumps({"design": [[["done", json.dumps({"items": plan}, ensure_ascii=False)]]], "items": acts, "implement": [[["done", "없음"]]], "fix": [[["done", "없음"]]]}, ensure_ascii=False)
    for name, text in files.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(text)
    git(repo, "init", "-q", "-b", "main")
    git(repo, "add", "-A")
    git(repo, "-c", "user.name=t", "-c", "user.email=t@localhost", "commit", "-q", "-m", "시작")


def scopes(s):
    inst = (s.data / "instance_id").read_text().strip()
    out = subprocess.run(["systemctl", "--user", "list-units", "--type=scope", "--no-legend", "--plain", f"hn-{inst}-*"], capture_output=True, text=True).stdout
    return [x.split()[0] for x in out.splitlines() if x.split()]


def rows(s, sql, *args):
    db = sqlite3.connect(f"file:{s.data / 'hacknyang.db'}?mode=ro", uri=True, timeout=10)
    db.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in db.execute(sql, args)]
    finally:
        db.close()


class Run:
    def __init__(self, n):
        self.n, self.rnd = n, random.Random(f"{a.seed}:{n}")
        r = self.rnd
        self.items, self.total = goal(r)
        kinds = r.sample(["kill", "kill", "worker", "worker", "disk", "disk", "limit", "cancel"], r.randint(2, 4))
        if len(set(kinds)) < 2:
            kinds.append("disk" if "disk" not in kinds else "kill")
        if "limit" in kinds:
            self.items[r.choice(list(self.items))]["limit"] = r.randint(2, 8)
        at = r.uniform(1, 14)  # 고장들은 서로 가까운 때에 몰아서 낸다. 하나가 아물기 전에 다음 것이 온다
        self.plan = sorted((round(max(.3, at + r.uniform(-1.5, 3)), 1), k, round(r.uniform(1, 6), 1)) for k in kinds if k != "limit")
        self.kinds, self.bad, self.done, self.wrote, self.log = sorted(kinds), [], {}, {}, []
        self.down, self.full, self.cancelled, self.resumes, self.finals = None, None, False, 0, 0
        self.ballast, self.late = BOX / "ballast", 0

    def fail(self, text):
        self.bad.append(text)

    def note(self, text):
        self.log.append(f"{time.time() - self.t0:.1f} {text}")

    # ── 고장 ──
    def hurt(self, kind, secs):
        self.note(kind)
        if kind == "kill" and not self.down:
            self.s.kill9()
            self.down = time.time() + secs / 3
        elif kind == "worker" and not self.down and (up := scopes(self.s)):
            unit = self.rnd.choice(up)
            group = subprocess.run(["systemctl", "--user", "show", "-p", "ControlGroup", "--value", unit], capture_output=True, text=True).stdout.strip()
            try:
                for pid in Path(f"/sys/fs/cgroup{group}/cgroup.procs").read_text().split():
                    os.kill(int(pid), signal.SIGKILL)
            except (OSError, ProcessLookupError):
                pass
        elif kind == "disk" and not self.full:
            self.full = time.time() + secs
            with open(self.ballast, "ab", 0) as f:
                size = 1 << 20
                while size:
                    try:
                        f.write(b"\0" * size)
                    except OSError:
                        size //= 2
        elif kind == "cancel":
            self.want_cancel = True

    def heal(self):
        now = time.time()
        if self.full and now > self.full:
            self.ballast.unlink(missing_ok=True)
            self.full = None
            self.note("disk ok")
        if not self.down and self.s.proc.poll() is not None:
            self.note(f"server exited {self.s.proc.returncode}")
            self.down = now
        if self.down and now > self.down:
            try:
                self.s.start()
                self.down = None
                self.note("server up")
            except (AssertionError, OSError):  # 디스크가 찬 동안에는 켜지지 않아도 된다
                self.down = now + 1
                if not self.full:
                    raise

    # ── 사람 ──
    def look(self):
        t = self.s.get(f"/tasks/{self.id}")
        for i in (t["goal"] or {}).get("items", []):
            if i["state"] == "done":
                if self.done.setdefault(i["id"], i["task"]) != i["task"]:
                    self.fail(f"끝났던 일 {i['id']}을 다시 했다: {self.done[i['id']]} → {i['task']}")
            elif i["id"] in self.done:
                self.fail(f"끝났던 일 {i['id']}이 {i['state']}({i['reason']})이 되었다")
        return t

    def act(self, t):
        if self.want_cancel and not self.cancelled:
            r = self.s.http.post(f"/tasks/{self.id}/cancel")
            self.note(f"cancel {r.status_code}")
            if r.status_code == 200:
                self.cancelled = True
            elif t["state"] == "succeeded" or r.status_code == 409:
                self.want_cancel = False
        for tid in [self.id, *(i["task"] for i in (t["goal"] or {}).get("items", []) if i["task"])]:
            x = t if tid == self.id else self.s.get(f"/tasks/{tid}")
            for p in x["pending_approvals"] if x["state"] == "waiting_approval" else []:
                if p["kind"] == "tool":
                    self.wrote.setdefault(p["subject"], set()).add(p["summary"]["preview"])
                self.s.http.post(f"/approvals/{p['id']}/approve")
        if t["state"] == "stopped" and not t["resume_at"] and not self.full and not self.want_cancel:
            self.resumes += 1
            self.note(f"resume ({t['reason']})")
            self.s.http.post(f"/tasks/{self.id}/resume")

    def play(self):
        self.t0, self.want_cancel = time.time(), False
        d = BOX / f"r{self.n}"
        d.mkdir()
        repo = d / "app"
        self.repo = repo
        self.s = Server(d, scenario="script", **{"HN_STEP_TIMEOUT": "20", "HN_PARTS": "2"})
        try:
            plant(self.items, self.total, repo)
            with open(d / "targets.toml", "a") as f:
                f.write(f'\n[app]\nrepo = "{repo}"\nprotected = ["tests/", "pyproject.toml", ".mock.json"]\ntest_cmd = {TEST}\n')
            self.id = self.s.post("/tasks", 201, target="app", task="모두 만들어라")["id"]
            self.t0, todo, idle, t = time.time(), list(self.plan), None, None
            while time.time() - self.t0 < 240:
                while todo and time.time() - self.t0 > todo[0][0]:
                    self.hurt(*todo.pop(0)[1:])
                self.heal()
                if not self.down:
                    try:
                        t = self.look()
                        self.act(t)
                    except AssertionError as e:  # 디스크가 찬 동안의 500. 그칠 때까지는 고장이다
                        if not self.full:
                            self.fail(f"고장이 그쳤는데 서버가 답하지 못한다: {str(e)[:200]}")
                            break
                    except Exception as e:
                        if self.s.proc.poll() is None and not self.full:
                            raise
                        self.note(type(e).__name__)
                    if t and t["state"] in ("succeeded", "failed", "cancelled") and not todo and not self.full and not self.down:
                        break
                    quiet = t and t["state"] in ("running", "queued") and not self.full and not self.down and not scopes(self.s)
                    idle = (idle or time.time()) if quiet else None
                    if idle and time.time() - idle > 25:
                        self.fail(f"도는 것이 없는데 {t['state']}라고 한다: 단계 {t['step']}")
                        break
                time.sleep(.2)
            else:
                self.fail(f"끝나지 않음: {t and (t['state'], t['reason'], t['last_error'])}")
            self.check(t)
        except Exception as e:
            self.fail(f"확인하지 못함: {type(e).__name__}: {str(e)[:300]}")
        finally:
            self.ballast.unlink(missing_ok=True)
            self.s.stop()
            left = scopes(self.s)
            if left:
                time.sleep(2)
                left = scopes(self.s)
            if left:
                self.fail(f"떠도는 샌드박스 {left}")
            shutil.rmtree(d, ignore_errors=True)
        return t

    def check(self, t):
        if self.bad:
            return
        time.sleep(.5)
        refs = git(self.repo, "for-each-ref", "--format=%(refname)", "refs/heads", "refs/tags").split()
        ref, tag = f"refs/heads/hn/{self.id}", f"refs/tags/hn-{self.id}"
        if t["state"] == "cancelled" or self.cancelled:
            if t["state"] != "cancelled":
                self.fail(f"취소했다고 답했는데 {t['state']}")
            if refs != ["refs/heads/main"]:
                self.fail(f"취소한 목표가 {refs}를 남겼다")
        elif t["state"] != "succeeded":
            self.fail(f"고장이 그쳤는데 끝까지 가지 못했다: {t['state']}({t['reason']}) {t['last_error']}")
        else:
            if sorted(refs) != sorted(["refs/heads/main", ref, tag]):
                self.fail(f"브랜치와 태그가 다르다: {refs}")
            if git(self.repo, "rev-list", "--count", f"main..{ref}") != "1":
                self.fail("커밋이 하나가 아니다")
            changed = git(self.repo, "diff", "--name-only", "main", ref).split()
            if sorted(changed) != sorted(f"src/app/{k}.py" for k in self.items):
                self.fail(f"들어간 파일이 다르다: {changed}")
            for k, i in self.items.items():
                text = git(self.repo, "show", f"{ref}:src/app/{k}.py")
                if text != i["text"].strip():
                    self.fail(f"{k}의 내용이 정답과 다르다")
                if i["text"] not in self.wrote.get(f"src/app/{k}.py", ()):
                    self.fail(f"{k}은 승인한 적이 없다")
            for r in rows(self.s, "SELECT item, COUNT(*) AS n FROM tasks WHERE goal_id=? AND state='succeeded' GROUP BY item", self.id):
                if r["n"] != 1:
                    self.fail(f"{r['item']}의 결과가 {r['n']}번 넘겨졌다")
        for r in rows(self.s, "SELECT task_id, COUNT(*) AS n, MAX(seq) AS top, MIN(seq) AS low FROM events GROUP BY task_id"):
            if (r["n"], r["low"]) != (r["top"], 1):
                self.fail(f"기록의 번호에 빈 곳이 있다: {r}")
        for wait in range(26):  # 디스크가 비워진 순간에 끝났을 수 있다. 서버는 1초마다 바로잡는다. 5초가 지나도 남으면 영영 남는 것이다
            if not (left := rows(self.s, "SELECT task_id, step FROM calls WHERE state='reserved'")):
                break
            time.sleep(.2)
        else:
            self.fail(f"정산하지 않은 호출 {left}")
        if wait:
            self.late = round(.5 + wait * .2, 1)
        if live := rows(self.s, "SELECT id, item, state FROM tasks WHERE state IN ('queued','running','waiting_approval')"):
            self.fail(f"끝난 뒤에도 도는 작업 {live}")


total, results, bad = Counter(), [], 0
start = time.time()
for n in range(a.first, a.first + a.runs):
    r = Run(n)
    t0 = time.time()
    t = r.play()
    end = t["state"] if t else "없음"
    total[end] += 1
    total.update({f"고장 {k}": 1 for k in set(r.kinds)})
    bad += bool(r.bad)
    results.append({"n": n, "kinds": r.kinds, "plan": r.plan, "end": end, "resumes": r.resumes, "secs": round(time.time() - t0, 1), "bad": r.bad, "late": r.late, "log": r.log if r.bad else []})
    print(f"{n:3} {'어김' if r.bad else '지킴'} {end:10} {'+'.join(r.kinds):28} 재개 {r.resumes} {results[-1]['secs']}초{f" (남은 호출은 {r.late}초 뒤 정산됨)" if r.late else ""}", flush=True)
    for b in r.bad:
        print(f"      {b}\n      {r.plan} {r.log}", flush=True)
    if r.bad and a.stop_at_first:
        break
assert results, "아무것도 돌리지 않은 것은 통과가 아니다"
out = {"runs": len(results), "broken": bad, "minutes": round((time.time() - start) / 60, 1), **total}
print(json.dumps(out, ensure_ascii=False))
if a.json:
    Path(a.json).write_text(json.dumps({**out, "results": results}, ensure_ascii=False, indent=1))
sys.exit(bool(bad))
