"""안전장치를 하나씩 빼 보고 시험이 알아채는지 센다. 저장소의 사본에서만 고친다. 공급자 호출 0회.

사용: .venv/bin/python tests/bench/unsafe.py [이름 ...]
한 안전장치를 두 겹으로 지키는 곳은 한 겹만 빼서는 드러나지 않는 것이 정상이다. 그런 곳은 두 겹을 함께 뺀 것도 넣었다.
"""
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
M, C, S, J, L = "hacknyang/manager.py", "hacknyang/conductor.py", "hacknyang/split.py", "hacknyang/judge.py", "hacknyang/ledger.py"
PY = [".venv/bin/python"]
UNIT = [*PY, "-m", "pytest", "-q", "-x", "tests/test_split.py", *(f"tests/{x}" for x in (
    "test_goal.py::test_how_many_run_together_follows_memory_and_the_setting", "test_goal.py::test_a_plan_changed_after_approval_is_not_run",
    "test_stability.py::test_a_full_disk_does_not_leave_a_task_running_forever", "test_stability.py::test_the_ledger_works_again_after_the_disk_was_full"))]


def goals(k):
    return [*PY, "-m", "pytest", "-q", "-x", "tests/test_goal.py", "-k", k]




def grade(only, n=36):
    return [*PY, "tests/bench/grade.py", "--goals", str(n), "--seed", "3", "--servers", "2", "--stop-at-first", "--only", only]


CHAOS = [*PY, "tests/bench/chaos.py", "--runs", "12", "--stop-at-first"]

PART = (M, 'if (own := self.led.task(task_id))["goal_id"] and not split.covers(', 'if (own := self.led.task(task_id))["goal_id"] and False and not split.covers(')
HAND = (M, "        if split.untouched(item[\"paths\"], changed) or not all(split.covers(item[\"paths\"], p) for p in changed):\n", "        if False:\n")
GAPS = (J, "    if gaps:  # ", "    if False:  # ")
STALE = (M, """            if current != tree:
                self.led.event(task_id, "engine", "result_changed", {"approved": tree, "actual": current})
                return {"stale": True}
        if ap""", """            if False:
                return {"stale": True}
        if ap""")
REF = (C, "        if commit is None or ref != commit:\n", "        if False:\n")
# 결과가 바뀐 것을 보는 이 두 곳은 두 겹을 함께 빼도 셋째(확정 직전에 나눈 일을 다시 세는 account)가 막았다. 그래서 한 겹씩만 뺀다
CASES = {
    "순환 검사": ([(S, "if loop := cycle({i[\"id\"]: i[\"after\"] for i in out}):", "if loop := None:")], UNIT),
    "없는 일을 가리키는지": ([(S, "if unknown := [a for a in i[\"after\"] if a not in ids]:", "if unknown := []:")], UNIT),
    "일의 수 한도": ([(S, "if len(items) > MAX_ITEMS:", "if False:")], UNIT),
    "승인한 계획의 지문": ([(C, '!= ap["input_hash"]:\n            raise self.Stop("approval_mismatch"', '== "":\n            raise self.Stop("approval_mismatch"')], UNIT),
    "메모리와 함께 돌릴 수": ([(C, "return running < self.cfg.parts and self.cfg.free_mb() >= mem + RESERVE_MB", "return True")], UNIT),
    "맡은 곳 밖의 쓰기 거절": ([PART], grade("trespass")),
    "맡은 곳 밖의 쓰기 거절 + 넘길 때 대조": ([PART, HAND], grade("trespass")),
    "바꾸지 않은 일(빈 결과) 판정 + 넘길 때 대조": ([GAPS, HAND], grade("lie,half")),
    "앞의 일이 실패하면 멈추기": ([(C, 'me["state"] = "blocked" if any(s in dead for s in front) else "ready" if all(s == "done" for s in front) else "waiting"', 'me["state"] = "ready"')], goals("failed_part or merged_and")),
    "앞의 일이 바탕에 들어 있는지": ([(C, "keys = [*keys, *(x[\"id\"] for x in self.state(goal[\"id\"], items) if x[\"state\"] == \"done\" and x[\"id\"] not in keys)]", "keys = [x[\"id\"] for x in self.state(goal[\"id\"], items) if x[\"state\"] == \"done\"]"),
                         (C, "                            break  # 끝났던", "                            pass  # 끝났던")], goals("nothing_starts")),
    "잡아 둔 예산과 쓴 예산을 가르기": ([("hacknyang/budget.py", "(Busy if limit - spent >= SMALLEST else Exhausted)", "(Exhausted)")], goals("neighbour_holds")),
    "부딪힘 알아채기": ([(C, "            if bad:\n                return None", "            if False:\n                return None")], goals("clash")),
    "합친 결과의 시험": ([(M, "            passed = code == 0\n", "            passed = True if task[\"split\"] else code == 0\n")], grade("breaks_together")),
    "일부만 끝났을 때 말하기": ([(C, "if len(done) < len(st) and not goal[\"partial\"]:", "if False:"), (C, "        raise self.Stop(\"goal_incomplete\", self.tell(st))\n\n    def _startable", "        return\n\n    def _startable"),
                         (C, "        if left and not goal[\"partial\"]:", "        if False:")], goals("failed_part")),
    "맡긴 일의 결과가 기록과 같은지": ([REF], goals("part_result_changed")),
    "승인한 결과와 확정할 결과": ([STALE], [*PY, "-m", "pytest", "-q", "-x", "tests/test_recovery.py", "tests/test_flow.py", "-k", "changed or tamper or stale"]),
    "하나만 따로 멈추거나 끝내지 못하게": ([(M, "        if task[\"goal_id\"]:\n            raise Conflict(f\"나눠 맡은", "        if False:\n            raise Conflict(f\"나눠 맡은")], goals("cancelled_as_a_whole")),
    "잃어버린 실행 바로잡기": ([(M, "                self.mend()\n", "")], CHAOS),
    "실패한 거래 되돌리기": ([(L, "        if self.db.in_transaction:\n            self.db.execute(\"ROLLBACK\")", "        pass")], UNIT),
    "끝난 일은 다시 하지 않기": ([(C, '        if i["state"] == "ready":\n            return True', '        if i["state"] in ("ready", "done"):\n            return True')], goals("merged_and or killed")),
    "시험이 없으면 확정하지 않기": ([(M, "        if code == 5:  # ", "        if code == 5:\n            code = 0\n        if False:  # ")], goals("without_any_test")),
}


def copy(to):
    """git이 아는 파일과, 하드링크로 나눠 쓰는 실행 환경."""
    names = subprocess.run(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"], cwd=ROOT, capture_output=True, check=True).stdout.decode().split("\0")
    for n in filter(None, names):
        if (ROOT / n).is_file():
            (to / n).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / n, to / n)
    for d in (".venv", ".tools"):
        if subprocess.run(["cp", "-al", ROOT / d, to / d], stderr=subprocess.DEVNULL).returncode:  # 다른 디스크면 하드링크를 만들 수 없다
            subprocess.run(["cp", "-a", ROOT / d, to], check=True)
    for link in (to / ".venv/bin").iterdir():  # 샌드박스에는 사본만 보인다. 원본을 가리키는 링크로는 워커가 뜨지 못한다
        real = (ROOT / ".venv/bin" / link.name).resolve()
        if link.is_symlink() and real.is_relative_to(ROOT):
            link.unlink()
            link.symlink_to(to / real.relative_to(ROOT))
    cfg = to / ".venv/pyvenv.cfg"
    text = cfg.read_text().replace(f"{ROOT}/", f"{to}/")
    cfg.unlink()  # 원본과 나눠 쓰는 파일이라 그 자리에서 고치면 원본도 바뀐다
    cfg.write_text(text)


want = sys.argv[1:] or list(CASES)
base = Path(tempfile.mkdtemp(prefix="hn-unsafe-"))
missed, broken = [], []
try:
    copy(base)
    # 아무것도 빼지 않은 사본에서 먼저 통과해야 한다. 그래야 뒤의 실패가 안전장치를 뺀 탓이다
    for cmd in [goals("merged_and"), grade("trespass")]:
        r = subprocess.run(cmd, cwd=base, capture_output=True, text=True)
        assert r.returncode == 0, f"고치지 않은 사본에서 실패했다: {(r.stdout + r.stderr)[-1500:]}"
    for name in want:
        edits, cmd = CASES[name]
        kept = {f: (base / f).read_text() for f, *_ in edits}
        for f, old, new in edits:
            t = (base / f).read_text()
            assert t.count(old) == 1, f"'{name}'의 자리를 {f}에서 {t.count(old)}곳 찾았다"
            (base / f).write_text(t.replace(old, new))
        t0 = time.time()
        r = subprocess.run(cmd, cwd=base, capture_output=True, text=True)
        for f, t in kept.items():
            (base / f).write_text(t)
        said = [x for x in (r.stdout + r.stderr).splitlines() if x.startswith(("FAILED", "ERROR", "[", "      "))]
        said.sort(key=lambda x: not x.startswith(("FAILED", "[")))
        ran = r.returncode == 1 and said and "no tests ran" not in r.stdout
        (missed if r.returncode == 0 else broken if not ran else []).append(name)
        print(f"{'놓침' if r.returncode == 0 else '알아챔' if ran else '돌지 않음'}  {name}  {time.time() - t0:.0f}초  {said[0].strip()[:150] if said else r.stderr[-200:]}", flush=True)
finally:
    shutil.rmtree(base, ignore_errors=True)
print(f"안전장치 {len(want)}개 가운데 {len(want) - len(missed) - len(broken)}개를 빼자 시험이 알아챘다" + (f". 놓침: {', '.join(missed)}" if missed else "") + (f". 돌지 않음: {', '.join(broken)}" if broken else ""))
sys.exit(bool(missed or broken))
