#!/usr/bin/env bash
# 자동 시험 전체를 서로 독립인 조각으로 나눠 동시에 실행한다(시험마다 전용 서버·폴더·포트). 하나라도 실패하면 1.
# 사용: ./check.sh [결과 폴더]    조각 수: HN_SHARDS(기본 5)
# HN_TEST_PG=1을 주면 같은 시험을 PostgreSQL 위에서 돌린다(이관 시험은 건너뛴다).
cd "$(dirname "$0")"
out="${1:-$(mktemp -d)}"; mkdir -p "$out"
n="${HN_SHARDS:-5}"; pids=(); rc=0
for ((i = 0; i < n; i++)); do
  HN_SHARD="$i/$n" .venv/bin/python -m pytest -q -rs --junitxml="$out/pytest-$i.xml" > "$out/pytest-$i.txt" 2>&1 & pids+=($!)
done
for i in "${!pids[@]}"; do wait "${pids[$i]}" || rc=1; grep -E "^(FAILED|ERROR|SKIPPED)|(passed|failed|error).* in " "$out/pytest-$i.txt"; done
.venv/bin/python - "$out" "$n" <<'P' || rc=1
import sys
import xml.etree.ElementTree as ET
suites = [s for i in range(int(sys.argv[2])) for s in ET.parse(f"{sys.argv[1]}/pytest-{i}.xml").iter("testsuite")]
total = {k: sum(int(s.get(k)) for s in suites) for k in ("tests", "failures", "errors", "skipped")}
print("합계: 실행 {tests}, 실패 {failures}, 오류 {errors}, 건너뜀 {skipped}".format(**total))
P
echo "결과: $out (종료 코드 $rc)"; exit $rc
