# NEXT — 이어서 할 일

현재: **v0.4.0.** 고양이 사무실이 HackNyang 홈페이지와 같은 건물, 같은 냥이로 바뀌었고, 저장소 전체를 처음으로 보안 점검해 찾은 약점을 모두 고쳤다. 클라우드에서 자동 시험 436개 중 433개가 통과했다. 1개는 전부터 있던 결함으로 실패했고, 샌드박스 상한 시험 2개는 그 컴퓨터에서 확인할 수 없었다. 로컬 대역 기준 합격, **실제 Claude·ChatGPT 구독 계정 연동은 미검증**.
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

1. 이전 버전의 `data/`가 있으면 먼저 복사한다. 원장이 v7로 바뀌면 이전 엔진으로 열 수 없다.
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

## 살펴볼 것

- [ ] `test_board_lists_what_needs_a_person`의 간헐 실패(취소 응답 30초 초과)는 샌드박스가 뜨는 도중의 취소가 멈추던 결함과 증상이 같다. 그 결함은 고쳤다([검증](docs/VERIFICATION.md#안정화에서-재현한-결함)). 그때의 기록이 없어 같은 원인이라고 확정하지는 못했다. 다시 나오면 서버의 asyncio 태스크부터 확인한다.
- [ ] 같은 프로젝트에 작업이 쌓여 있으면, 최종 승인을 받은 작업의 커밋이 다음 작업의 차례 뒤로 밀릴 수 있다(다음 작업이 승인을 기다리는 동안 `queued`로 남는다). 결과는 맞지만 기다리게 된다. 확정할 작업을 먼저 보낼지 정한다.
- [ ] 검토가 정해진 말(high·medium·low) 밖의 낯선 심각도(`P0` 등)를 쓰면 `low`로 본다. 실제 모델이 어떤 말을 쓰는지 보고 정한다.
- [ ] `failed`로 끝난 작업의 작업 폴더(`data/worktrees/<작업>`)는 살펴볼 수 있게 남기지만, 지우는 명령이 없다. 보존 기간이나 정리 명령을 정한다.

## 2. 로드맵

| 순서 | 내용 | 상태 |
|---|---|---|
| 0.1.0 | 8단계 흐름, 구독 워커, 승인, 복구 | 끝 (2026-12-21) |
| 0.1.1 | 멈춤·취소·복구 안정화, 여러 프로젝트 | 끝 (2026-12-23) |
| 0.2.0 | 엔진 기록 보강, 고양이 사무실 | 끝 (2026-12-24) |
| 0.3.0 | 걷는 냥이와 네오 | 끝 (2026-12-24) |
| 0.4.0 | 홈페이지와 같은 사무실, 저장소 전체 보안 점검, 라이선스 Apache-2.0, 발행 문(`git gate`) | 끝 (2026-12-26). [개발 기록](docs/HISTORY.md#홈페이지와-같은-사무실-2026-12-26) |
| 0.4.x | 실기에서 찾은 문제 수정, 중계 허용 목록과 한도 신호 보정, 묻자마자 죽은 Claude 워커의 재개([한계](docs/VERIFICATION.md#그-밖의-한계)) | 위의 1번 뒤 |
| 0.5 | **Windows에서 아이콘으로 열기.** 따로 이식하지 않고 같은 리눅스판을 WSL2 안에서 돌린다. 코드는 하나만 유지한다 | 다음 개발 |
| 0.6 | 저장소 등록 절차 다듬기, 역할별 워커 지정(예: 설계와 검토를 다른 구독에) | |
| 0.7 | 로컬 LLM 워커 | |
| 이후 | 실제 원격 Windows 빌드, 목표를 여러 작업으로 나눠 배정, 서명·배포는 별도 결정 | |

### 0.5를 시작할 때 먼저 확인할 것

- [ ] WSL2의 Ubuntu에서 `bwrap`과 `systemd-run --user`가 그대로 도는가(`/etc/wsl.conf`의 `systemd=true`, cgroup v2의 메모리와 프로세스 수 상한). `./check.sh`의 격리 시험이 판정한다
- [ ] Windows 브라우저가 WSL2의 `hn-….localhost`에 닿는가(일회용 링크의 출처 검사 포함)
- [ ] 아이콘이 할 일: 서버가 꺼져 있으면 켜고, `hnctl web`의 링크를 브라우저로 연다. 창을 닫아도 진행 중인 작업은 계속된다

### 0.6을 위해 준비된 것과 정할 것

| 항목 | 지금 있는 것 | 손댈 곳 | 먼저 정할 것 |
|---|---|---|---|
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
- 커밋 전에 `./check.sh`. 화면을 바꾸면 360px 폭도 확인한다.
- 발행 전에는 실제로 쓸 Ubuntu 22.04에서도 전체 시험을 돌린다. 클라우드에서만 통과하는 결함이 있었다([개발 기록](docs/HISTORY.md#발행-직전에-찾은-것-그림의-형식-2026-12-24)).
- 새 종류의 파일을 화면에 더하면 `hacknyang/api.py`에 형식(`mimetypes.add_type`)을 정한다.
