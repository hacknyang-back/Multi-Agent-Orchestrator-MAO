"""무과금 검증 증거 수집. 사용: .venv/bin/python evidence.py --step N [--skip-tests]

자동 시험 전체 → STEP 1·2 흐름의 회귀(전용 서버를 127.0.0.1에 띄우고 hnctl과 실제 브라우저로 거부·승인·강제 종료·재개·취소,
PostgreSQL 이관) → 해당 단계의 시연(tests/demos.py) 순서로 실행하고 ~/hn-evidence/pocN/<run-id>/ 에 재현 명령·환경·기대값·실제값·판정을 남긴다. 유료 호출은 0회다(HN_LIVE=0, Fake 워커).
"""
import argparse
import json
import os
import platform
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from importlib.metadata import version
from pathlib import Path

import httpx
from websockets.sync.client import connect

from hacknyang import demo_target, gitops, sandbox
from hacknyang.config import ROOT, Config

sys.path.insert(0, str(ROOT / "tests"))
import demos  # noqa: E402 — 단계별 시연
import browser  # noqa: E402 — 시험과 같은 최소 브라우저 드라이버
import pglocal  # noqa: E402
from conftest import Server, db_tool, dsn_file  # noqa: E402

TASK = "한글과 영문을 보존하고 영문 대문자를 소문자로 바꾸는 slugify를 추가하라. 앞뒤 공백은 없애고 연속 공백은 하이픈 하나로 합쳐라."
TARGET = Path.home() / "hn-poc-target"
args = argparse.ArgumentParser()
args.add_argument("--step", type=int, required=True, choices=range(2, 8))
args.add_argument("--skip-tests", action="store_true")
args = args.parse_args()
run_id = datetime.now().strftime("%Y%m%d-%H%M%S")
OUT = Path.home() / "hn-evidence" / f"poc{args.step}" / run_id
checks, log = [], []
WORKERS_USED = "Fake(모의)" if args.step < 7 else "Fake(모의)와 구독 워커(설치된 Claude·Codex CLI를 로컬 스텁에 연결, 실제 계정·외부 호출 없음)"


def sh(*cmd, **kw):
    return subprocess.run(cmd, capture_output=True, text=True, cwd=ROOT, **kw)


def check(name, expected, actual, kind):
    ok = expected == actual
    checks.append({"시험": name, "기대값": expected, "실제값": actual, "판정": "PASS" if ok else "FAIL", "구분": kind})
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}: {actual!r}")


def hnctl(*args):
    p = sh(".venv/bin/hnctl", *args, env=ENV)
    log.append(f"$ hnctl {' '.join(args)}\n{p.stdout}{p.stderr}")
    return p


def serve():
    proc = subprocess.Popen([sys.executable, "-m", "hacknyang.api"], cwd=ROOT, env=ENV)
    for _ in range(100):
        try:
            httpx.get(f"{URL}/tasks/x", timeout=1)  # 토큰 없이 접속만 확인
            break
        except httpx.TransportError:
            time.sleep(0.1)
    # 토큰을 보내기 전에, 이 포트를 듣는 것이 방금 띄운 서버인지 확인한다(다른 프로세스가 포트를 선점한 경우 차단).
    owner = sh("ss", "-ltnpH", f"sport = :{port}").stdout
    if proc.poll() is not None or f"pid={proc.pid}," not in owner:
        proc.kill()
        raise SystemExit(f"포트 {port}의 소유자가 전용 서버가 아닙니다. 중단합니다.")
    return proc


def kill9(proc):
    """이 스크립트가 띄운 전용 서버만 강제 종료한다."""
    assert proc.args[-1] == "hacknyang.api" and proc.poll() is None
    log.append(f"$ kill -9 {proc.pid}   # 전용 시험 서버 비정상 종료 재현")
    proc.send_signal(signal.SIGKILL)
    proc.wait()


def wait(task, pred, timeout=60):
    end = time.time() + timeout
    while time.time() < end:
        t = API.get(f"/tasks/{task}").json()
        if pred(t):
            return t
        time.sleep(0.1)
    raise SystemExit(f"대기 시간 초과: {t['state']} {t['reason']} {t['last_error']}")


def pending(task, kind):
    return wait(task, lambda t: t["state"] == "waiting_approval" and t["pending_approvals"]
                and t["pending_approvals"][0]["kind"] == kind)["pending_approvals"][0]


def task_id(out):
    return out.split("작업 ID     : ")[1].split()[0]


# ── 준비 ──
for d in (OUT.parent.parent, OUT.parent, OUT):
    d.mkdir(mode=0o700, exist_ok=True)
if not TARGET.exists():
    demo_target.create(TARGET)
elif "HackNyang Orchestrator 연습용 저장소" not in (TARGET / "README.md").read_text():
    raise SystemExit(f"{TARGET}는 이 프로젝트의 연습 저장소가 아닙니다. 건드리지 않고 중단합니다.")
cfg = Config()
port = cfg.port
with socket.socket() as s:
    if s.connect_ex(("127.0.0.1", port)) == 0:  # 기존 프로세스는 건드리지 않고 빈 루프백 포트로 옮긴다
        s2 = socket.socket()
        s2.bind(("127.0.0.1", 0))
        port = s2.getsockname()[1]
        s2.close()
ENV = {**os.environ, "HN_LIVE": "0", "HN_PORT": str(port), "HN_FAKE_SCENARIO": "demo",
       "HN_AUTH_DIR": str(Path(tempfile.gettempdir()) / "hn-no-auth"), "HN_STUB_UPSTREAM": "", "HN_STUB_CODEX": ""}  # 사용자의 실제 로그인은 보지 않는다
URL = f"http://127.0.0.1:{port}"
sandbox.check()

env = {
    "run_id": run_id, "engine_commit": gitops.git(ROOT, "rev-parse", "HEAD"),
    "engine_dirty": bool(gitops.git(ROOT, "status", "--porcelain")),
    "os": sh("lsb_release", "-ds").stdout.strip(), "kernel": platform.release(), "python": platform.python_version(),
    "packages": {p: version(p) for p in ("langgraph", "langgraph-checkpoint-sqlite", "langgraph-checkpoint-postgres", "psycopg",
                                         "postgresql-binaries", "claude-agent-sdk", "pyjwt", "fastapi",
                                         "uvicorn", "websockets", "httpx", "aiosqlite", "pytest")},
    "bubblewrap": sh("bwrap", "--version").stdout.strip(), "systemd": sh("systemctl", "--version").stdout.split("\n")[0],
    "git": sh("git", "--version").stdout.strip(), "podman": shutil.which("podman"), "docker": shutil.which("docker"),
    "cgroup_controllers_delegated": Path(f"/sys/fs/cgroup/user.slice/user-{os.getuid()}.slice/user@{os.getuid()}"
                                         ".service/cgroup.controllers").read_text().split(),
    "cpus": os.cpu_count(), "mem": sh("free", "-h").stdout.splitlines()[1], "disk": sh("df", "-h", str(Path.home())).stdout.splitlines()[-1],
    "port": port, "HN_LIVE": "0", "worker": WORKERS_USED, "paid_calls": 0,
}
(OUT / "environment.json").write_text(json.dumps(env, ensure_ascii=False, indent=2))

# ── 1. 자동 시험 전체 ──
if not args.skip_tests:
    print("자동 시험 전체 실행 중(약 4~5분)…")
    p = sh("./check.sh", str(OUT))
    (OUT / "pytest.txt").write_text(p.stdout + p.stderr)
    check("자동 시험 전체(종료 코드)", 0, p.returncode, "실제 격리·Git·API·브라우저 / 워커는 Fake·스텁")
    check("건너뛴 시험", [], [ln for ln in p.stdout.splitlines() if ln.startswith("SKIPPED")], "실제")

# ── 2. hnctl 사용자 흐름 ──
print(f"데모 흐름 실행 (127.0.0.1:{port})")
server = serve()
API = httpx.Client(base_url=URL, headers={"Authorization": f"Bearer {cfg.token}"}, timeout=30)
try:
    base = gitops.head(TARGET)
    task = task_id(hnctl("start", "--target", "demo", "--task", TASK).stdout)
    a = pending(task, "tool")
    hnctl("status", task)
    hnctl("approvals", task)
    hnctl("deny", a["id"], "--reason", "이 파일은 수정 대상에서 제외")
    old = pending(task, "tool")
    kill9(server)                                   # 구현 중(도구 응답 대기) 비정상 종료
    server = serve()
    st = hnctl("status", task).stdout
    check("구현 중 강제 종료 후 상태", True, "stopped" in st and "server_restart" in st, "실제")
    check("끊긴 승인 요청 재사용 거부", True, "stale_approval" in hnctl("approve", old["id"]).stderr, "실제")
    hnctl("resume", task)
    a = pending(task, "tool")
    check("재개 후 같은 파일을 새 요청으로 다시 물음", ("src/textkit/slugify.py", True), (a["subject"], a["id"] != old["id"]), "실제")
    hnctl("approve", a["id"])
    final = pending(task, "final")
    hnctl("approvals", task)
    check("최종 승인 전 커밋·태그 없음", "", gitops.git(TARGET, "tag", "--list", f"hn-{task}"), "실제 Git")
    kill9(server)                                   # 최종 승인 대기 중 비정상 종료
    server = serve()
    check("재시작 뒤 최종 승인 요청 유지", final["id"], pending(task, "final")["id"], "실제")
    hnctl("approve", final["id"])
    done = wait(task, lambda t: t["state"] in ("succeeded", "failed", "stopped"))
    hnctl("status", task)
    watch = hnctl("watch", task, "--after-seq", "0").stdout

    events = API.get(f"/tasks/{task}/events").json()
    (OUT / "events.json").write_text(json.dumps(events, ensure_ascii=False, indent=1))
    (OUT / "approvals.json").write_text(json.dumps(API.get(f"/tasks/{task}/approvals", params={"all": True}).json(),
                                                   ensure_ascii=False, indent=1))
    commits = gitops.git(TARGET, "log", "--all", "--format=%H", f"--grep=HN-Task: {task}").split()
    tags = gitops.git(TARGET, "tag", "--list", f"hn-{task}").split()
    check("작업 최종 상태", "succeeded", done["state"], "실제 흐름 / 워커는 Fake")
    check("커밋 수", 1, len(commits), "실제 Git")
    check("태그 수", 1, len(tags), "실제 Git")
    check("태그 대상 = 커밋", commits[:1], [gitops.git(TARGET, "rev-parse", f"hn-{task}")], "실제 Git")
    check("커밋 tree = 승인된 결과물", final["summary"]["tree"], gitops.git(TARGET, "rev-parse", f"{commits[0]}^{{tree}}"), "실제 Git")
    files = gitops.git(TARGET, "ls-tree", "-r", "--name-only", commits[0]).split()
    check("거부한 NOTES.md 없음 / 승인한 구현 파일 있음", (False, True), ("NOTES.md" in files, "src/textkit/slugify.py" in files), "실제")
    check("main은 그대로(자동 병합 없음)", base, gitops.head(TARGET), "실제 Git")
    started = [(e["step"], e["data"]["session_id"], e["data"]["resumed"]) for e in events if e["kind"] == "started"]
    impl = [s for s in started if s[0] == "implement"]
    check("설계 실행 횟수", 1, sum(1 for e in events if e["step"] == "design" and e["kind"] == "step_started"), "모의 워커")
    check("재개 전후 구현 세션 동일", True, len(impl) == 2 and impl[0][1] == impl[1][1] and impl[1][2], "모의 세션")
    check("거부 사유가 워커에 전달됨", True, any("거부 사유 수신: 이 파일은 수정 대상에서 제외" in e["data"].get("text", "") for e in events), "모의 워커")
    check("seq 누락·중복", list(range(1, len(events) + 1)), [e["seq"] for e in events], "실제 원장")
    lines = [ln for ln in watch.splitlines() if ln[:4].strip().isdigit()]
    check("WebSocket 재생 건수 = 원장 건수", len(events), len(lines), "실제")
    with connect(f"ws://127.0.0.1:{port}/tasks/{task}/events?after_seq={len(events) // 2}",
                 additional_headers={"Authorization": API.headers["authorization"]}) as ws:
        tail = [json.loads(m)["seq"] for m in ws]
    check("after_seq 재접속 구간", list(range(len(events) // 2 + 1, len(events) + 1)), tail, "실제")
    reviews = final["summary"]["reviews"]
    check("두 검토가 승인 대상 tree에 묶임", [("code_review", final["summary"]["tree"]), ("req_review", final["summary"]["tree"])],
          [(r["role"], r["tree"]) for r in reviews], "실제 배선 / 모의 판정")
    check("재시작해도 검토는 역할마다 1회, 세션 4개 모두 다름", (1, 1, 4),
          (*(sum(e["step"] == r and e["kind"] == "step_started" for e in events) for r in ("code_review", "req_review")),
           len({s[1] for s in started})), "모의 세션")
    check("사용량 출처(강제 종료된 호출은 0이 아니라 미확인)", (["interrupted", "mock"], True),
          (done["usage"]["sources"], done["usage"]["cost_unknown"]), "모의 수치(실제 과금 아님)")

    # ── 3. CLI에서 시작한 작업을 실제 브라우저에서 이어 받기 ──
    web = task_id(hnctl("start", "--target", "demo", "--task", TASK).stdout)
    link = sh(".venv/bin/hnctl", "web", web, env=ENV).stdout.split()[-1]  # 일회성 코드는 기록에 남기지 않는다
    log.append("$ hnctl web " + web + "\n(일회용 링크는 증거에 남기지 않음)")
    chrome = browser.Browser()
    try:
        p = chrome.page(link)
        p.see("파일 쓰기를 승인할까요?")
        p.click("멈춤")
        p.see("직접 멈췄습니다")
        check("웹에서 멈춤 → CLI에서 확인", True, "user_pause" in hnctl("status", web).stdout, "실제 브라우저")
        p.click("재개")
        p.see("파일 쓰기를 승인할까요?")
        check("웹에서 재개 → CLI에서 확인", True, "도구 승인 — NOTES.md" in hnctl("status", web).stdout, "실제 브라우저")
        p.type("#reason", "선택 파일 제외")
        p.click("거절")
        p.see("src/textkit/slugify.py 파일에")
        kill9(server)
        p.see("연결 끊김")
        server = serve()
        p.see("서버가 다시 시작되어 멈췄습니다")
        p.click("재개")
        p.see("src/textkit/slugify.py 파일에")
        p.click("승인")
        p.see("이 결과를 확정할까요?")
        p.until("document.querySelector('#toast').hidden")  # 알림이 사라진 뒤 촬영
        p.shot(OUT / "web-final-approval.png")
        p.size(360, 740)
        p.shot(OUT / "web-final-approval-360px.png")
        p.click("승인")
        wait(web, lambda t: t["state"] == "succeeded")
        p.until("document.querySelector('#link').textContent === ''")  # 서버가 끝난 스트림을 닫음 = 마지막 기록까지 받음
        p.see("완료")
        p.size(1280, 900)
        p.until("document.querySelector('#toast').hidden")
        p.shot(OUT / "web-done.png")
        ledger = [e["seq"] for e in API.get(f"/tasks/{web}/events").json()]
        check("화면 기록 = 원장 (멈춤·강제 종료·재연결 뒤)", ledger,
              p.js("[...document.querySelectorAll('#log .n')].map(n => +n.textContent)"), "실제 브라우저")
        check("브라우저 저장소·스크립트에서 보이는 인증 정보", ["", 0],
              p.js("[document.cookie, localStorage.length + sessionStorage.length]"), "실제 브라우저")
        check("스크립트 예외·CSP 위반", [], p.problems(), "실제 브라우저")
        check("웹에서 확정한 태그 1개", f"hn-{web}", gitops.git(TARGET, "tag", "--list", f"hn-{web}"), "실제 Git")
    finally:
        chrome.close()

    # 결과물 동작 확인: 호스트가 아니라 격리 샌드박스에서 실행
    copy = cfg.data / "run" / f"evidence-{run_id}"
    gitops.export_tree(TARGET, gitops.git(TARGET, "rev-parse", f"hn-{task}^{{tree}}"), copy)
    code = "import sys; sys.path.insert(0, 'src'); from textkit.slugify import slugify; print(repr(slugify('  Docker   실습  ')), repr(slugify('')))"
    out = subprocess.run(sandbox.argv("hn-evidence", ["python", "-c", code], work=copy), capture_output=True, text=True).stdout.strip()
    shutil.rmtree(copy)
    check("slugify('  Docker   실습  '), slugify('')", "'docker-실습' ''", out, "실제 격리 실행")

    # pause · resume · cancel
    t2 = task_id(hnctl("start", "--target", "demo", "--task", TASK).stdout)
    pending(t2, "tool")
    check("pause", True, "user_pause" in hnctl("pause", t2).stdout, "실제")
    hnctl("resume", t2)
    pending(t2, "tool")
    check("cancel", True, "cancelled" in hnctl("cancel", t2).stdout, "실제")
    check("cancel 후 resume 거부", True, "invalid_transition" in hnctl("resume", t2).stderr, "실제")
    check("취소한 작업의 커밋·태그 없음", "", gitops.git(TARGET, "tag", "--list", f"hn-{t2}"), "실제 Git")

    # 필수 검사
    ss = sh("ss", "-ltnH", f"sport = :{port}").stdout
    check("루프백 바인딩", [f"127.0.0.1:{port}"], sorted({ln.split()[3] for ln in ss.splitlines()}), "실제")
    check("다른 출처·호스트의 요청 거부", (401, 421),
          (httpx.post(f"{URL}/tasks", headers={"Origin": "http://evil.example"}, json={"target": "demo", "task": "x"}).status_code,
           httpx.get(f"{URL}/targets", headers={"Host": "evil.example"}).status_code), "실제")
    check("무인증 HTTP 거부", 401, httpx.get(f"{URL}/tasks/{task}").status_code, "실제")
    try:
        connect(f"ws://127.0.0.1:{port}/tasks/{task}/events").close()
        ws_status = "accepted"
    except Exception as e:
        ws_status = getattr(getattr(e, "response", None), "status_code", repr(e))
    check("무인증 WebSocket 거부", 403, ws_status, "실제")
    check("--live 요청은 HN_LIVE=0에서 거절(모의로 바꾸지 않음)", True,
          "live_not_ready" in hnctl("start", "--target", "demo", "--task", TASK, "--live").stderr, "실제")
    check("남은 샌드박스 유닛", [], sandbox.stop_leftovers(cfg.instance), "실제")
finally:
    server.terminate()
    server.wait(10)

# ── 4. PostgreSQL 이관·이어가기·복귀. 기본 data/가 아니라 임시 폴더의 별도 인스턴스에서만 한다 ──
print("PostgreSQL 이관 시연")
tmp = Path(tempfile.mkdtemp(prefix="hnev"))
pg, inst = pglocal.LocalPg(), Server(tmp)
try:
    def tool(*args, **extra):
        p = db_tool(inst, *args, **extra)
        log.append(f"$ {' '.join(f'{k}={v}' for k, v in extra.items())} python -m hacknyang.db {' '.join(args)}\n{p.stdout}{p.stderr}")
        return p

    moved, stay = inst.new_task(), None
    ask = inst.to_final(moved)
    stay = inst.new_task()
    ask2 = inst.to_final(stay)
    inst.stop()
    dsn = dsn_file(inst, pg.database("demo"))
    check("이관 실패(전환 직전 강제 종료) 뒤 사용하는 DB", (137, True),
          (tool("to-postgres", "--dsn-file", dsn, HN_CRASH_AT="db_before_switch").returncode, "SQLite" in tool("status").stdout), "실제 PostgreSQL")
    inst.start()
    check("원본으로 복귀: 기다리던 승인 요청 유지", ask["id"], inst.pending(moved, "final")["id"], "실제")
    inst.stop()
    r = tool("to-postgres", "--dsn-file", dsn)
    check("다시 이관", 0, r.returncode, "실제 PostgreSQL")
    report = json.loads((max(inst.data.glob("backup-*/report.json"), key=lambda f: f.stat().st_mtime)).read_text())
    (OUT / "db-report.json").write_text(json.dumps(report, ensure_ascii=False, indent=1))
    check("대조에서 다른 항목", [], [x["item"] for x in report if not x["same"]], "실제 PostgreSQL")
    inst.start()
    inst.post(f"/approvals/{ask['id']}/approve")
    inst.wait(moved, "succeeded")
    check("이관 전 승인 요청에 이관 뒤 응답 → 커밋·태그", [1, 1], [len(x) for x in inst.refs(moved)], "실제 PostgreSQL·Git")
    seqs = [e["seq"] for e in inst.events(moved)]
    check("이관을 건넌 작업의 seq 누락·중복", list(range(1, len(seqs) + 1)), seqs, "실제 PostgreSQL")
    inst.stop()
    r = tool("rollback")
    check("복귀", (0, True), (r.returncode, "SQLite" in tool("status").stdout), "실제 PostgreSQL")
    inst.start()
    check("PostgreSQL에서 끝난 작업은 원본에서 다시 실행하지 않음", "db_rollback", inst.get(f"/tasks/{moved}")["reason"], "실제")
    inst.post(f"/approvals/{ask2['id']}/approve")
    inst.wait(stay, "succeeded")
    check("손대지 않은 작업은 원본에서 확정", [1, 1], [len(x) for x in inst.refs(stay)], "실제 Git")
    check("앞서 확정한 작업의 커밋·태그는 그대로", [1, 1], [len(x) for x in inst.refs(moved)], "실제 Git")
finally:
    inst.stop()
    pg.close()
    shutil.rmtree(tmp)

# ── 5. 이번 단계의 시연 ──
if demo := getattr(demos, f"step{args.step}", None):
    print(f"STEP {args.step} 시연")
    demo(check, log, OUT)

(OUT / "hnctl-transcript.txt").write_text("\n".join(log))
(OUT / "target-git.txt").write_text(sh("git", "-C", str(TARGET), "log", "--all", "--decorate", "--format=%h %d %s", "-15").stdout)
# 증거에 비밀값이 섞이지 않았는지 확인
leak = [f.name for f in OUT.rglob("*") if f.is_file() and (cfg.token in f.read_text(errors="ignore") or "sk-ant-" in f.read_text(errors="ignore"))]
check("증거에 토큰·키 없음", [], leak, "실제")
(OUT / "checks.json").write_text(json.dumps(checks, ensure_ascii=False, indent=1))
failed = [c for c in checks if c["판정"] == "FAIL"]
rows = "\n".join(f"| {c['시험']} | `{c['기대값']}` | `{c['실제값']}` | {c['판정']} | {c['구분']} |" for c in checks)
(OUT / "summary.md").write_text(
    f"# PoC {args.step} 무과금 검증 증거 · {run_id}\n\n"
    f"- 엔진 커밋 `{env['engine_commit'][:12]}`{' (미커밋 변경 있음)' if env['engine_dirty'] else ''} · 유료 워커 호출 **0회** (HN_LIVE=0)\n"
    f"- 워커는 {WORKERS_USED}. 격리(bwrap+systemd 스코프)·원장·API·Git은 실제 동작. **실기(실제 Claude) 합격 기준은 이 증거로 판정하지 않는다.**\n"
    f"- 재현: `.venv/bin/python evidence.py --step {args.step}` · 환경은 `environment.json`, 명령과 출력은 `hnctl-transcript.txt`\n"
    f"- 데모 작업 ID: CLI `{task}`, 웹 `{web}`\n"
    f"- 결과: {len(checks) - len(failed)}/{len(checks)} PASS\n\n"
    f"| 시험 | 기대값 | 실제값 | 판정 | 구분 |\n|---|---|---|---|---|\n{rows}\n")
for f in OUT.rglob("*"):
    f.chmod(0o700 if f.is_dir() else 0o600)
print(f"\n증거: {OUT}\n결과: {len(checks) - len(failed)}/{len(checks)} PASS")
sys.exit(1 if failed else 0)
