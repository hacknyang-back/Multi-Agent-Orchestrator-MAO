"""시험 전용 PostgreSQL. 임시 폴더의 소켓으로만 열고(TCP 포트 없음) 끝나면 통째로 지운다."""
import shutil
import subprocess
import tempfile
from pathlib import Path

try:
    import postgresql_binaries
except ImportError:
    postgresql_binaries = None


class LocalPg:
    def __init__(self):
        self.bin = postgresql_binaries.bin()
        self.dir = Path(tempfile.mkdtemp(prefix="hnpg"))  # 소켓 경로 길이 제한 때문에 pytest 폴더를 쓰지 않는다
        self._run("initdb", "-D", self.dir / "data", "-A", "peer", "--locale=C", "--encoding=UTF8")
        self.start()

    def _run(self, name, *args):
        # 로그를 파이프로 받으면 떠 있는 서버가 물려받아 끝나지 않는다
        with open(self.dir / "cmd.log", "a") as log:
            subprocess.run([self.bin / name, *args], stdout=log, stderr=log, check=True, timeout=60)

    def start(self):
        self._run("pg_ctl", "-D", self.dir / "data", "-w", "-l", self.dir / "log",
                  "-o", f"-k {self.dir} -c listen_addresses='' -c fsync=off", "start")

    def stop(self, mode="immediate"):
        self._run("pg_ctl", "-D", self.dir / "data", "-w", "-m", mode, "stop")

    def database(self, name) -> str:
        """비어 있는 데이터베이스를 만들고 접속 문자열을 돌려준다."""
        self._run("createdb", "-h", self.dir, name)
        return f"host={self.dir} dbname={name}"

    def close(self):
        try:
            self.stop()
        except subprocess.CalledProcessError:
            pass  # 시험이 이미 멈춘 경우
        shutil.rmtree(self.dir)
