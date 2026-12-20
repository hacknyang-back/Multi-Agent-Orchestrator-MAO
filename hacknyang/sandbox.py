"""비특권 격리 경계: bubblewrap(사용자 네임스페이스) + systemd 사용자 스코프(cgroup 제한).

호스트 홈·본 저장소 .git·엔진 DB·런타임 소켓은 마운트하지 않는다. 격리가 불가능하면 호스트에서 대신 실행하지 않는다.
"""
import os
import shutil
import subprocess
import uuid
from pathlib import Path

from .config import ROOT

VENV = ROOT / ".venv"
PYHOME = ROOT / ".tools" / "python"  # uv가 설치한 Python (venv가 이 아래 별칭 경로를 가리킨다)
RUNNERS = ROOT / "hacknyang" / "runners"


class SandboxUnavailable(Exception):
    pass


def check():
    """격리 도구가 실제로 동작하는지 확인. 실패하면 이유를 담아 예외."""
    for tool in ("bwrap", "systemd-run", "taskset"):
        if not shutil.which(tool):
            raise SandboxUnavailable(f"{tool} 없음")
    p = subprocess.run(argv("hn-check", ["true"], work=ROOT / "hacknyang" / "runners"), capture_output=True, text=True)
    if p.returncode:
        raise SandboxUnavailable(p.stderr.strip()[-300:])


def argv(unit: str, cmd: list[str], *, work: Path, work_rw=False, session: Path | None = None,
         socket: Path | None = None, runner=False, env: dict | None = None,
         mem="1G", tasks=256) -> list[str]:
    """샌드박스 실행 인자. unit에는 엔진 인스턴스·작업·시도가 들어간다(정리 시 소유 확인용)."""
    a = ["systemd-run", "--user", "--scope", "--quiet", "--collect", f"--unit={unit}-{uuid.uuid4().hex[:6]}",
         "-p", f"MemoryMax={mem}", "-p", "MemorySwapMax=0", "-p", f"TasksMax={tasks}", "--",
         # cpu 컨트롤러가 사용자 세션에 위임되지 않아 CPU는 코어 1개 고정으로 제한한다.
         "taskset", "-c", str(os.cpu_count() - 1),
         "bwrap", "--unshare-all", "--die-with-parent", "--new-session", "--cap-drop", "ALL",
         "--ro-bind", "/usr", "/usr", "--symlink", "usr/lib", "/lib", "--symlink", "usr/lib64", "/lib64",
         "--symlink", "usr/bin", "/bin", "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp",
         "--ro-bind", str(VENV), str(VENV), "--ro-bind", str(PYHOME), str(PYHOME),
         "--bind" if work_rw else "--ro-bind", str(work), "/work", "--chdir", "/work",
         "--clearenv", "--setenv", "PATH", f"{VENV}/bin:/usr/bin", "--setenv", "HOME", "/tmp",
         "--setenv", "LANG", "C.UTF-8", "--setenv", "PYTHONDONTWRITEBYTECODE", "1"]
    if (work / ".git").is_file():
        a += ["--ro-bind", str(work / ".git"), "/work/.git"]  # 워커가 Git 포인터를 바꿔치기하지 못하게
    if runner:
        a += ["--ro-bind", str(RUNNERS), "/opt/hn/runners", "--setenv", "PYTHONPATH", "/opt/hn"]
    if session:
        a += ["--bind", str(session), "/session"]
    if socket:
        a += ["--ro-bind", str(socket.parent), "/run/hn"]
    for k, v in (env or {}).items():
        a += ["--setenv", k, v]
    # bwrap의 루트는 기본이 쓰기 가능한 tmpfs다. 모든 마운트를 만든 뒤 읽기 전용으로 바꾼다(/tmp만 쓰기 가능).
    return a + ["--remount-ro", "/", "--"] + cmd


def stop_leftovers(instance: str) -> list[str]:
    """이 엔진 인스턴스 라벨이 붙은 잔여 스코프만 정리한다. 다른 서비스·다른 인스턴스는 건드리지 않는다."""
    out = subprocess.run(["systemctl", "--user", "list-units", "--type=scope", "--no-legend", "--plain",
                          f"hn-{instance}-*"], capture_output=True, text=True).stdout
    units = [line.split()[0] for line in out.splitlines() if line.split()]
    for u in units:
        subprocess.run(["systemctl", "--user", "stop", u], capture_output=True)
    return units
