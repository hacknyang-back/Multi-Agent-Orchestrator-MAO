"""격리 속성을 플래그가 아니라 실제 실행으로 확인한다."""
import json
import os
import subprocess
from pathlib import Path

import pytest

from hacknyang import sandbox
from hacknyang.config import ROOT

PROBE = r'''
import json, os, socket, sys
def can(fn):
    try: fn(); return True
    except Exception: return False
st = dict(l.split(":\t") for l in open("/proc/self/status").read().splitlines() if ":\t" in l)
print(json.dumps({
  "root": sorted(os.listdir("/")),
  "home": sorted(os.listdir(os.environ["HOST_HOME"])),
  "workspace": sorted(os.listdir(os.path.dirname(os.environ["ENGINE_ROOT"]))),
  "engine": sorted(os.listdir(os.environ["ENGINE_ROOT"])),
  "docker_sock": os.path.exists("/var/run/docker.sock") or os.path.exists("/run/user"),
  "write_root": can(lambda: open("/x", "w")), "write_usr": can(lambda: open("/usr/x", "w")),
  "write_work": can(lambda: open("/work/probe.txt", "w")), "write_tmp": can(lambda: open("/tmp/x", "w")),
  "write_git_pointer": can(lambda: open("/work/.git", "w")),
  "cap_eff": st["CapEff"], "no_new_privs": st["NoNewPrivs"], "uid": os.getuid(),
  "net": can(lambda: socket.create_connection(("1.1.1.1", 443), 2)),
  "ifaces": sorted(n for _, n in socket.if_nameindex()),
  "cpus": len(os.sched_getaffinity(0)), "pids_visible": len([p for p in os.listdir("/proc") if p.isdigit()]),
  "env": sorted(k for k in os.environ if k not in ("HOST_HOME", "ENGINE_ROOT")),
}))
'''


def run(cmd, tmp_path, **kw):
    work = tmp_path / "work"
    work.mkdir(exist_ok=True)
    (work / ".git").write_text("gitdir: /nonexistent\n")
    env = {"HOST_HOME": str(Path.home()), "ENGINE_ROOT": str(ROOT)}
    return subprocess.run(sandbox.argv("hn-test-probe", cmd, work=work, env=env, **kw),
                          capture_output=True, text=True, timeout=60,
                          env={**os.environ, "ANTHROPIC_API_KEY": "sk-ant-DUMMY-MUST-NOT-LEAK"})


@pytest.mark.parametrize("rw", [False, True])
def test_isolation_properties(tmp_path, rw):
    p = run(["python", "-c", PROBE], tmp_path, work_rw=rw)
    assert p.returncode == 0, p.stderr
    r = json.loads(p.stdout)
    # 호스트 홈에는 읽기 전용으로 묶은 Python 환경으로 가는 경로만 존재한다.
    # ~/.claude·~/.ssh·다른 프로젝트 폴더·엔진 DB(data/)·소스·지시서는 보이지 않는다.
    top = ROOT.relative_to(Path.home()).parts[0]  # 저장소를 홈의 어디에 clone했든
    assert r["home"] == [top] and r["workspace"] == [ROOT.name] and r["engine"] == [".tools", ".venv"]
    assert not r["docker_sock"]
    assert r["root"] == ["bin", "dev", "home", "lib", "lib64", "proc", "tmp", "usr", "work"], "/etc·/var·/run 없음"
    assert not r["write_root"] and not r["write_usr"], "루트는 읽기 전용"
    assert r["write_work"] is rw, "설계·시험은 읽기 전용, 구현만 쓰기 가능"
    assert not r["write_git_pointer"], "Git 포인터는 구현 단계에서도 읽기 전용"
    assert r["write_tmp"], "임시 공간은 tmpfs"
    assert int(r["cap_eff"], 16) == 0 and r["no_new_privs"] == "1" and r["uid"] != 0
    assert not r["net"] and r["ifaces"] == ["lo"], "네트워크 없음"
    assert r["cpus"] == 1 and r["pids_visible"] <= 3, "CPU 1코어 고정, 호스트 프로세스는 보이지 않음"
    assert r["env"] == ["HOME", "LANG", "PATH", "PWD", "PYTHONDONTWRITEBYTECODE"], "호스트 환경 변수(키 포함)는 상속되지 않는다"


def test_tasks_cannot_see_each_other(tmp_path):
    """작업 간 격리: 한 작업의 샌드박스에서 다른 작업의 작업 폴더·세션 디렉터리는 존재하지 않는다."""
    for task in ("taskA", "taskB"):
        for kind in ("worktrees", "sessions"):
            d = tmp_path / kind / task
            d.mkdir(parents=True)
            (d / f"marker-{task}.txt").write_text(f"{task} 전용")
    code = ("import os\nfound = []\nfor root, dirs, files in os.walk('/'):\n"
            "    dirs[:] = [d for d in dirs if d not in ('proc', 'usr', 'dev', '.venv', '.tools')]\n"
            "    found += [f for f in files if f.startswith('marker-')]\nprint(sorted(found))\n")
    p = subprocess.run(sandbox.argv("hn-test-iso", ["python", "-c", code], work=tmp_path / "worktrees" / "taskA",
                                    work_rw=True, session=tmp_path / "sessions" / "taskA", runner=True),
                       capture_output=True, text=True, timeout=60)
    assert p.stdout.strip() == "['marker-taskA.txt', 'marker-taskA.txt']", p.stdout + p.stderr


def test_memory_limit_is_enforced(tmp_path):
    p = run(["python", "-c", "b = bytearray(400 * 1024 * 1024); print('allocated')"], tmp_path, mem="64M")
    assert "allocated" not in p.stdout and p.returncode != 0, "메모리 상한 초과 시 종료"


def test_process_limit_is_enforced(tmp_path):
    code = ("import subprocess, sys\nps = []\ntry:\n"
            "    for _ in range(200): ps.append(subprocess.Popen(['sleep', '5']))\n"
            "except Exception as e: print('blocked', len(ps))\n"
            "else: print('unlimited')\n"
            "finally:\n    [p.kill() for p in ps]\n")
    p = run(["python", "-c", code], tmp_path, tasks=20)
    assert "blocked" in p.stdout and "unlimited" not in p.stdout, p.stdout + p.stderr


def test_dummy_secret_never_reaches_runner_sandbox(tmp_path):
    """호스트 환경에 더미 키가 있어도 러너 샌드박스의 환경·파일 어디에도 나타나지 않는다."""
    code = ("import os, subprocess\nblob = open('/proc/self/environ', 'rb').read().decode(errors='ignore')\n"
            "blob += subprocess.run(['grep', '-rs', 'DUMMY-MUST-NOT-LEAK', '/work', '/tmp', '/session', '/opt/hn'],"
            " capture_output=True, text=True).stdout\nprint('LEAK' if 'DUMMY-MUST-NOT-LEAK' in blob else 'CLEAN')\n")
    session = tmp_path / "session"
    session.mkdir()
    p = run(["python", "-c", code], tmp_path, runner=True, session=session)
    assert p.stdout.strip() == "CLEAN", p.stdout + p.stderr
