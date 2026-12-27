# NEXT — 이어서 할 일

현재: **v0.5.0.** 아르콘이 큰 목표를 나눠 여러 냥이에게 함께 맡기고, 합친 결과를 다시 시험해 한 번에 확인받는다. @@TESTS_NEXT@@ **실제 Claude·ChatGPT 구독 계정 연동은 미검증**이고, 나눠 맡기기도 모의 워커로만 시험했다.
배경: [개발 기록](docs/HISTORY.md) · [검증](docs/VERIFICATION.md) · [아키텍처](docs/ARCHITECTURE.md)

## 0. 다른 컴퓨터에서 이어받기

```bash
git clone https://github.com/hacknyang-back/Multi-Agent-Orchestrator-MAO.git   # 이미 있으면 git switch main && git pull
cd Multi-Agent-Orchestrator-MAO
./bootstrap.sh --extra postgres
./check.sh                                                  # 전체 시험. 느린 컴퓨터는 HN_SHARDS=3
.venv/bin/python -m hacknyang.demo_target ~/hn-poc-target   # 연습용 저장소
.venv/bin/python -m hacknyang.api                           # 다른 터미널에서 .venv/bin/hnctl web, 위쪽 '사무실'
```

개발은 `main`에서 가지를 내어 한다. 이 버전의 작업은 모두 `main`에 있고, 따로 남겨 둔 가지는 없다.

사무실을 고칠 때:

| 하려는 일 | 고칠 곳 (`hacknyang/`) |
|---|---|
| 냥이의 이름, 맡는 일, 배정 | `web/office/office-story.js`의 `CATS`, `HOME`, `BUILDERS` |
| 새 이벤트를 장면으로 | `office-story.js`의 `FOLD`와 `feed.py`의 `FIELDS`. 작업 화면의 `web/app.js` `KIND`에도 이름을 단다 |
| 걷는 냥이가 갈 곳 | `office-story.js`의 `goal`, 걷는 냥이는 `CATS`의 `walks` |
| 길, 서는 자리, 앞을 가리는 가구 | `office-walk-parts.js`(자리표), 걷는 빠르기와 시간은 `office-walk.js`의 `PACE`, `GIFT`, `MOST`. [그림을 준비한 과정](docs/OFFICE_ART.md) |
| 움직임의 모양과 빠르기 | `office-paint.js`, 장면 사이의 시간은 `office-story.js`의 `hold` |
| 화면의 배치 | `office.js`, `office.css`. 모든 규칙을 `.office-page` 안에 둔다 |

- **그림은 확정본이다. 냥이를 다시 그리거나 고치지 않는다.** 배치는 이름표를 켜면 보인다. 원본은 [홈페이지 저장소](https://github.com/hacknyang-back/hacknyang-back.github.io)의 `src/office/`에 있고 두 곳의 그림을 같게 유지한다. 한쪽을 바꾸면 다른 쪽도 바꾼다([옮긴 과정](docs/OFFICE_ART.md#홈페이지와-같은-사무실로-2026-12-26)).
- **쉬는 사무실의 산책은 일처럼 보이면 안 된다.** 열린 작업이나 결정할 일이 있으면 산책하지 않는다. `test_cats_stroll_only_while_the_office_rests`가 지킨다.
- 글꼴 주아는 쓰는 글자만 담았다(`office-jua.woff2`, 622자). 그림 위의 말풍선이나 제목에 새 글자를 쓰면 그 글자만 다른 글꼴로 나온다. 그때는 원본(Google Fonts의 Jua)에서 `pyftsubset --flavor=woff2`로 글자를 더해 다시 만든다.
- 장면을 더 길게 하지 않는다. `test_office_moves_with_the_real_ledger_and_takes_decisions`는 끝까지 30초를 기다리는데 한가한 VM에서 29.2초가 걸린다. 더 늘리려면 밀린 장면을 줄이는 방법부터 정한다.
- 시험은 `tests/test_office.py`. 냥이의 실제 위치는 `document.querySelector('.stage canvas').paint.where('dock')`처럼 묻는다. `HN_SHOT_DIR=<폴더>`를 주면 장면을 찍어 둔다.

## 1. 실제 계정 연동 확인 (최우선, 계정 주인이 함께)

준비:

1. 이전 버전의 `data/`가 있으면 먼저 복사한다. 원장이 v8로 바뀌면 이전 엔진으로 열 수 없다(켤 때 스스로 사본을 만들지만 한 벌 더 둔다).
2. `.venv/bin/python -m hacknyang.api`를 켜고 `hnctl policy apply`. `HN_LIVE`는 켜지 않는다.
3. **claude.ai의 추가 사용량과 ChatGPT의 크레딧·자동 충전을 끈다.**
4. `claude setup-token` → `hnctl login claude`, 그리고 `hnctl login codex` (브라우저가 다른 컴퓨터면 안내하는 `ssh -L`을 먼저).
5. 공급자의 최신 이용 정책과 모델 이름을 확인한다.

작은 요청을 워커별로 한 건씩 시험하며 확인:

- [ ] Claude: 로그인, 첫 호출, 파일 승인, 확정까지
- [ ] Codex: 로그인, 토큰 갱신, 첫 호출, 확정까지
- [ ] 중계가 거절한 요청 항목이 있는가 (`relay: 허용하지 않는 …`)
- [ ] 한도·추가 사용량 헤더의 실제 이름과 값 → `relay.py` 보정
- [ ] 검토가 JSON 형식을 지키는가
- [ ] 긴 대화와 압축 뒤에도 토큰 집계가 맞는가
- [ ] 한도에 실제로 닿았을 때의 대기·전환·자동 재개
- [ ] 큰 목표 하나를 나눠 맡겨 보기: 모델이 나눈 계획의 형식을 지키는가, 나눌 필요가 없는 일을 나누지 않는가, 한도를 얼마나 쓰는가. 처음에는 `HN_PARTS=1`로

## 살펴볼 것

- [ ] `test_board_lists_what_needs_a_person`의 간헐 실패(취소 응답 30초 초과)는 아직 **확정하지 못했다.** 2026-12-28에 셋씩 겹쳐 30번 돌렸지만 한 번도 나오지 않았다. 다시 나오면 서버의 asyncio 태스크부터 확인한다.
- [ ] 함께 돌릴 수는 시작하는 순간의 남은 메모리로 정한다. 막 시작한 일이 아직 쓰지 않은 메모리는 세지 않는다. 프로젝트 여럿에서 `HN_WORKERS`를 2 이상으로 올리고 함께 나눠 맡기는 경우는 시험하지 않았다.
- [ ] 끝난 일의 결과(`refs/hn-parts/*`)는 지우지 않고 저장소에 남는다. 얼마나 둘지 정한다.

지난 판에 적혀 있던 넷 가운데 셋은 v0.5.0에서 고쳤다: 승인한 커밋이 차례 뒤로 밀리던 것, 낯선 심각도, 실패한 작업의 폴더 정리.

## 2. 로드맵

| 순서 | 내용 | 상태 |
|---|---|---|
| 0.1.0 | 8단계 흐름, 구독 워커, 승인, 복구 | 끝 (2026-12-21) |
| 0.1.1 | 멈춤·취소·복구 안정화, 여러 프로젝트 | 끝 (2026-12-23) |
| 0.2.0 | 엔진 기록 보강, 고양이 사무실 | 끝 (2026-12-24) |
| 0.3.0 | 걷는 냥이와 네오 | 끝 (2026-12-24) |
| 0.4.0 | 홈페이지와 같은 사무실, 저장소 전체 보안 점검, 라이선스 Apache-2.0, 발행 문(`git gate`) | 끝 (2026-12-26). [개발 기록](docs/HISTORY.md#홈페이지와-같은-사무실-2026-12-26) |
| 0.5.0 | 총괄하는 아르콘: 나누기, 함께 하기, 모으기, 다시 시험. 정답지 채점과 깨 보기 | 끝 (2026-12-28). [개발 기록](docs/HISTORY.md#총괄하는-아르콘-2026-12-27--28) |
| 0.5.x | 실기에서 찾은 문제 수정, 중계 허용 목록과 한도 신호 보정 | 위의 1번 뒤 |
| 0.6 | **Windows에서 아이콘으로 열기.** 따로 이식하지 않고 같은 리눅스판을 WSL2 안에서 돌린다. 코드는 하나만 유지한다 | 다음 개발 |
| 0.7 | 저장소 등록 절차 다듬기, 역할별 워커 지정(예: 설계와 검토를 다른 구독에, 나눠 맡은 일마다 다른 구독에) | |
| 0.8 | 로컬 LLM 워커 | |
| 이후 | 실제 원격 Windows 빌드, 서명·배포는 별도 결정 | |

만들면서 떠올랐지만 하지 않은 것(정해야 할 수 있음):

- 계획을 승인하면 그 안의 쓰기는 묻지 않기. 편하지만 승인을 느슨하게 한다. 한다면 사람이 목표마다 켜는 것이어야 한다
- 승인하기 전에 사람이 계획을 직접 고치기. 지금은 까닭을 적어 다시 쓰게 한다
- 냥이가 움직이는 동안의 사무실도 가볍게 하기. CPU는 거의 전부 화면에 올리는 데 든다. 움직인 곳만 올리도록 그리는 방식을 바꿔야 한다
- 나눈 일을 다시 나누기. 지금은 한 겹뿐이다

### 0.6을 시작할 때 먼저 확인할 것

- [ ] WSL2의 Ubuntu에서 `bwrap`과 `systemd-run --user`가 그대로 도는가(`/etc/wsl.conf`의 `systemd=true`, cgroup v2의 메모리와 프로세스 수 상한). `./check.sh`의 격리 시험이 판정한다
- [ ] Windows 브라우저가 WSL2의 `hn-….localhost`에 닿는가(일회용 링크의 출처 검사 포함)
- [ ] 아이콘이 할 일: 서버가 꺼져 있으면 켜고, `hnctl web`의 링크를 브라우저로 연다. 창을 닫아도 진행 중인 작업은 계속된다

### 0.7을 위해 준비된 것과 정할 것

| 항목 | 지금 있는 것 | 손댈 곳 | 먼저 정할 것 |
|---|---|---|---|
| 나눠 맡기기 | 일은 보통의 작업이고, 함께 돌릴지는 `conductor.room` 한 곳이 정한다 | 일마다 워커를 고르려면 `conductor._begin`이 넘기는 워커 | 한도를 구독 둘에 나눠 쓸지 |
| 여러 프로젝트 | 프로젝트마다 한 작업씩, 서로 막지 않음. 프로젝트별 상태 표시 | | 기본 `HN_WORKERS`를 2로 올릴지(메모리 측정 뒤) |
| 저장소 등록 | `targets.toml`의 칸을 하나씩 검사해 까닭을 알림(`Config.target_problem`) | 등록 명령이나 화면은 없음. 워커가 쓸 수 없는 곳에 두는 원칙은 유지 | 등록을 `hnctl`에 둘지, 파일 편집으로 충분한지 |
| 역할별 워커 | 워커는 이미 호출과 단계마다 기록되고(`calls.worker`, `step_runs.worker`), 사용량도 역할별·워커별로 갈린다 | 고르는 곳은 `Manager._choose` 하나. 지금은 작업의 워커만 본다 | 정책(`policy.toml`)에 둘지, 작업을 시작할 때 고를지. 한도로 넘길 때 역할 지정을 지킬지 |

## 3. 정해야 할 것

- PostgreSQL 실제 전환 시점(여러 사람이나 여러 컴퓨터에서 쓰게 될 때).

## 4. 개발을 이어갈 때 지킬 것

- 기본 DB는 SQLite. PostgreSQL 이관·복귀 기능은 보존한다.
- 유료 API와 추가 크레딧으로 자동 전환하지 않는다. `HN_LIVE=0`이 기본.
- 실제 AI 호출은 계정 주인이 승인하고 함께할 때만.
- 공식 인증 방식만 쓴다. 다른 도구의 로그인 파일을 읽지 않는다.
- 격리할 수 없으면 실행하지 않는다. 모의 시험 통과를 실기 통과로 적지 않는다.
- 버전을 낼 때는 [CLAUDE.md](CLAUDE.md)의 "끝날 때" 순서를 따른다. 저장소 전체 점검은 v0.4.0에서 했으므로 다음부터는 바뀐 곳만 본다.
- **나눠 맡기기를 고치면** `tests/bench/grade.py`(정답지 채점)와 `tests/bench/chaos.py`(깨 보기)를 크게 돌리고, 안전장치를 더하거나 옮기면 `tests/bench/unsafe.py`에도 그 줄을 넣는다. 정규 시험에는 작은 묶음만 있다.
- 첫 화면은 120KB를 넘지 않는다. 이제 300바이트쯤 남았다. 나눠 맡기기의 화면은 필요할 때만 받는 `web/goal.js`에 넣는다.
- 커밋 전에 `./check.sh`. 화면을 바꾸면 360px 폭도 확인한다.
- 발행 전에는 실제로 쓸 Ubuntu 22.04에서도 전체 시험을 돌린다. 클라우드에서만 통과하는 결함이 있었다([개발 기록](docs/HISTORY.md#발행-직전에-찾은-것-그림의-형식-2026-12-24)).
- 새 종류의 파일을 화면에 더하면 `hacknyang/api.py`에 형식(`mimetypes.add_type`)을 정한다.
