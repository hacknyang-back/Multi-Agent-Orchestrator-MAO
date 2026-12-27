"""정답지 채점과 깨 보기의 작은 묶음. 큰 묶음은 tests/bench/의 도구를 손으로 돌린다."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(os.environ.get("HN_TEST_PG") == "1", reason="원장 파일(SQLite)을 직접 읽어 대조한다")


def bench(tmp_path, name, *args):
    out = tmp_path / "out.json"
    r = subprocess.run([sys.executable, f"tests/bench/{name}.py", *args, "--json", str(out)], cwd=ROOT, capture_output=True, text=True, timeout=1500)
    assert r.returncode == 0, "\n".join(x for x in r.stdout.splitlines() if not x.startswith("INFO"))[-3000:] + r.stderr[-1000:]
    return json.loads(out.read_text())


def test_twelve_goals_against_the_answer_sheet(tmp_path):
    got = bench(tmp_path, "grade", "--goals", "12", "--seed", "7", "--servers", "1")
    assert got["goals"] == 12 and len(got["shapes"]) == 9, "모양 아홉 가지가 모두 나온다"
    assert got["넘긴 일"] == got["넘길 수 있던 일"] > 0


def test_overlapping_faults_leave_nothing_undone(tmp_path):
    got = bench(tmp_path, "chaos", "--runs", "3", "--seed", "5")
    assert got["runs"] == 3 and got["broken"] == 0
