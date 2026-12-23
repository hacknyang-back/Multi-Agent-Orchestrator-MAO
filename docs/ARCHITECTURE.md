# 아키텍처

[README](../README.md) · [사용 안내](GUIDE.md) · [개발 기록](HISTORY.md) · [검증](VERIFICATION.md)

## 원칙

1. **흐름과 실행을 나눈다.** LangGraph는 다음 단계와 분기만 정하고, 실행·재시도·취소·복구·Git 변경은 Execution Manager가 소유한다.
2. **원장이 사실이다.** 화면과 CLI는 원장에 적힌 뒤에 발행된 이벤트만 본다. 작업마다 `seq`가 이어지고 `after_seq`로 재생한다.
3. **도구 승인과 결과 확정은 다른 승인이다.** 최종 승인, 시험, 커밋은 같은 결과물(tree)에 묶인다. 바뀌면 다시 검증한다.
4. **돈이 드는 길은 사람이 직접 고를 때만 열린다.**
5. **격리할 수 없으면 실행하지 않는다.** 호스트에서 대신 돌리지 않는다.

## 구성 요소

| 파일 (`hacknyang/`) | 역할 |
|---|---|
| `api.py` · `webauth.py` | FastAPI. 127.0.0.1 고정, HTTP·WebSocket 인증, 일회용 링크 → 세션 쿠키 |
| `cli.py` | `hnctl`. 공개 API만 호출 |
| `web/` | 빌드 단계와 외부 요청이 없는 정적 화면. CLI와 같은 API를 쓴다 |
| `feed.py` · `web/office/` | 고양이 사무실: 모든 작업의 소식(`/events`)과 그 소식으로 움직이는 화면 |
| `workflow.py` | LangGraph: 설계 → 구현 → 시험 → 정책 → 두 검토 → 판정 → 승인 → 확정 |
| `manager.py` | 상태, 시도, 승인, 재개, 취소, 한도 대기, 워커 전환, Git 확정 |
| `ledger.py` · `db.py` · `pg.py` | 실행 원장(SQLite), 선택적 PostgreSQL 이관·복귀 |
| `policy.py` · `judge.py` | 정책 판정, 통합 판정과 재작업 |
| `budget.py` · `audit.py` | 예산 예약·정산, 시간·증거 |
| `workers.py` · `chatgpt.py` | 워커 종류와 과금 방식, ChatGPT 로그인과 토큰 갱신 |
| `runners/` | 샌드박스 안에서 도는 러너: 모의, Claude(Agent SDK), Codex(`app-server`), 파일 도구와 권한 정책 |
| `sandbox.py` | 격리 경계 (bubblewrap + systemd 사용자 스코프) |
| `relay.py` | 공급자로 나가는 유일한 길 |
| `gitops.py` | 호스트만 하는 Git 동작 |
| `remote.py` · `remote_providers.py` | 원격 Windows 빌드 계약 (기본은 모의) |

## 한 작업의 흐름

```mermaid
sequenceDiagram
  participant U as 사람
  participant M as Manager
  participant R as 샌드박스 러너
  participant Y as 중계
  participant P as 공급자
  U->>M: 요청
  M->>R: 설계 (작업 폴더 읽기 전용)
  R->>Y: 모델 호출
  Y->>P: 검사 후 전달
  M->>R: 구현
  R-->>M: 파일 쓰기 요청
  M-->>U: 승인 요청
  U->>M: 승인 또는 거부(사유)
  M->>M: 시험 · 정책 검사 (별도 샌드박스)
  M->>R: 코드 리뷰 · 요구사항 검증 (읽기 전용 사본)
  M-->>U: 최종 승인 요청 (diff · 시험 · 검토)
  U->>M: 승인
  M->>M: 로컬 커밋 · 태그 (main에는 병합하지 않음)
```

## 고양이 사무실

```mermaid
flowchart LR
  L[(실행 원장)] --> F[feed.py<br/>정해 둔 기록과 항목만]
  F -->|WebSocket /events| O[office.js<br/>화면, 결정할 일, 차례]
  O --> S[office-story.js<br/>기록 하나 = 장면 하나]
  S --> P[office-paint.js<br/>그림 위의 움직임]
```

- **기록이 없으면 움직임도 없다.** 장면은 원장의 이벤트에서만 나온다. 기록과 관계없는 것은 숨쉬기, 눈 깜빡임, 꼬리, 그림에 처음부터 있던 음표와 말풍선뿐이다.
- **결정할 일은 장면에서 짐작하지 않는다.** 서버가 첫 화면과 같은 목록(`audit.board`)을 함께 보내고, 승인 창은 작업 화면의 것을 그대로 쓴다.
- `/events`는 작업마다 마지막으로 보낸 `seq` 다음만 잇는다. 이어받기 위치는 없고, 다시 이으면 `start`와 함께 처음부터 받는다. 인증은 작업별 스트림과 같다. 에이전트의 글, 거절한 까닭, 시험 출력, 파일 내용은 보내지 않는다(`feed.FIELDS`가 허용 목록).
- 그림은 확정된 원본이다. 냥이를 다시 그리지 않고 테두리(`office-parts.js`)를 따라 오려 조금 늘이거나 기울인다.
- 파일은 이 화면을 열 때만 받는다(약 0.55MB, 고해상도 화면은 약 0.73MB). 첫 화면의 120 KB 상한은 그대로다.

## 격리

- 워커와 시험은 각각 별도 샌드박스: 사용자 네임스페이스, 읽기 전용 루트, `/tmp`만 tmpfs, capability 0, no-new-privileges, **네트워크 없음**, 메모리·프로세스 수 제한, CPU 1코어 고정.
- 보이는 것은 작업별 worktree, 세션 폴더, 읽기 전용 Python 환경뿐이다. 호스트 홈, 본 저장소의 `.git`, 엔진 DB, 다른 작업은 보이지 않는다.
- 설계 단계와 검토 역할은 쓸 수 없다. 시험은 승인·커밋될 tree를 그대로 꺼낸 사본에서 돈다.
- 끝낼 때는 systemd 스코프를 통째로 SIGKILL로 끝낸다. 뜨는 도중에는 `--die-with-parent`가 아직 걸리지 않아, 바깥 프로세스만 죽이면 안쪽 워커가 남기 때문이다.
- 샌드박스 종료, 중계 닫기, 호출 정산은 멈춤·취소·서버 종료가 겹쳐 와도 끝까지 한다(`sandbox.uncut`).

## 중계와 자격 증명

워커 샌드박스는 unix 소켓 하나로만 밖과 통한다. 호스트의 중계는 목적지와 경로를 고정하고, 설정된 모델과 허용 목록에 있는 요청 형태만 전달한다. 모르는 항목은 거절한다.

| 워커 | 자격 증명 (본인 소유 0600) | 샌드박스 안 | 나가는 곳 |
|---|---|---|---|
| Claude 구독 | `claude.token` | 공식 CLI의 환경에만. 유일한 예외 | `api.anthropic.com/v1/messages` |
| ChatGPT 구독 | `chatgpt.json` | 없음 | `api.openai.com/v1/responses` |
| Claude API (선택) | `anthropic.key` | 없음 | `api.anthropic.com/v1/messages` |

`~/.claude`와 `~/.codex`의 로그인은 읽지 않는다. ChatGPT 토큰은 암호화하지 않은 0600 파일이다.

## 한도, 전환, 자동 재개

- 한도 신호는 워커의 말이 아니라 **중계가 공급자 응답에서** 읽는다.
- `on_limit = switch`(기본): 다른 구독 워커가 요청, 계획, 앞선 승인·거부, 시험 결과를 원장에서 받아 새 세션으로 이어간다. 맡을 워커가 없으면 가장 먼저 풀리는 시각까지 기다린다.
- 기다리는 시각은 원장에 있어 서버를 다시 켜도 유지된다. 시각을 모르면 추측하지 않고 사람에게 묻는다.
- 유료 추가 사용량으로 보이는 신호가 오면 `paid_credit`으로 멈추고 뒤의 요청을 보내지 않는다. 자동 전환 대상에 유료 API는 넣을 수 없다.

## 주요 설계 결정

| 결정 | 이유 |
|---|---|
| Podman 대신 bubblewrap + systemd 스코프 | 추가 설치와 sudo 없이 동작 |
| SQLite 기본, PostgreSQL 선택 | 1인 사용에 충분. 이관은 행·순서·상태를 모두 대조한 뒤에만 전환 |
| Codex 내장 도구를 끄고 MAO의 파일 도구만 제공 | 두 워커가 같은 권한 정책과 승인 화면을 쓴다. 저장소의 `AGENTS.md`는 지시로 읽지 않는다 |
| 다른 워커의 세션은 이어 쓰지 않음 | 공급자 사이에 세션 형식이 다르다. 원장에서 맥락을 다시 만든다 |
| 검토 결과만으로 확정하지 않음 | 에이전트의 자기 평가는 근거가 아니다 |
| 웹 주소가 `hn-….localhost` | 쿠키는 포트를 구분하지 않으므로 같은 컴퓨터의 다른 웹 서비스에 가지 않게 |

## 확장 지점

| 바꿀 것 | 한 곳 |
|---|---|
| 워커 종류 | `workers.py`의 표, `relay.py`의 공급자 규칙, 러너 |
| 이번 호출을 누가 맡는가 | `Manager._choose`. 고른 워커는 호출과 단계에 기록된다 |
| 무엇을 함께 돌리는가 | `Manager.lanes`(프로젝트마다 하나)와 `slot`(전체 `HN_WORKERS`) |
| 프로젝트 설정의 검사 | `Config.target_problem` |
| 어느 냥이가 무엇을 맡는가 | `office-story.js`의 `CATS`, `HOME`, `BUILDERS`. 새 이벤트를 장면으로 만들려면 `FOLD`와 `feed.FIELDS`에 한 줄씩 |
| 사용량과 시간의 집계 | `ledger.tally`, `audit.metrics`. 화면과 `hnctl`은 여기서 나온 값만 보여 준다 |

다른 워커(예: 로컬 LLM)는 `workers.py`에 한 줄, `relay.py`에 공급자 규칙, 필요하면 러너를 더한다. Responses API를 말하는 로컬 서버라면 Codex 러너를 그대로 쓰고 중계 목적지를 루프백으로 고정하면 된다. 아직 만들거나 시험하지 않았다.

## 디자인

HackNyang Shared Foundation 1.0.0에서 MAO에 맞는 것만 가져왔다. 색·간격 토큰과 상태색의 뜻은 그대로 쓰고(`web/sf/`, 수정하지 않음), 브랜드 금색은 검은 면에만, 호박색은 "내가 결정할 차례"에만 쓴다. 공통 화면 틀과 글꼴 파일은 무거워서 쓰지 않았고, 첫 화면 전송량 120 KB 상한을 시험이 지킨다. 마스코트는 공식 그림 [`MAO.png`](../MAO.png)를 잘라서만 쓴다.
