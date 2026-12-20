# 검증

[README](../README.md) · [아키텍처](ARCHITECTURE.md) · [NEXT.md](../NEXT.md)

## 판정

**v0.1.0-alpha: 로컬 대역 기준 합격, 실제 계정은 전부 미검증.**
외부 AI 호출 0회, 실제 계정 로그인 0회, 유료 API 호출 0회, 원격 빌드 요청 0회.

| 시험 | 결과 |
|---|---|
| 자동 시험, SQLite | 353개 통과, 실패 0, 건너뜀 0 |
| 자동 시험, PostgreSQL | 337개 통과, 실패 0, 16개 건너뜀(SQLite에서 시작해야 하는 이관·원장 시험) |
| STEP 7 검사(시험 전체 + 흐름 재현) | 59/59 |

검증한 도구: claude-agent-sdk 0.2.200(내장 Claude CLI 2.1.353), codex-cli 0.177.1, Ubuntu 22.04, Python 3.12, Chromium.

## 재현

```bash
./bootstrap.sh --extra postgres
./check.sh                            # 전체 시험 (SQLite). 느린 컴퓨터는 HN_SHARDS=3 ./check.sh
HN_TEST_PG=1 ./check.sh               # 같은 시험을 PostgreSQL 위에서
.venv/bin/python evidence.py --step 7 # 시험 + 흐름 재현, ~/hn-evidence/poc7/ 에 기록
```

필요한 것이 없으면 해당 시험은 `SKIPPED`로 표시된다: Codex CLI(Codex 워커 시험), Chromium(화면 시험), PostgreSQL 클라이언트.
격리 시험(`bwrap`, `systemd-run --user`)은 건너뛰지 않으며, 저장소가 홈 폴더 아래에 있다고 가정한다.

## 무엇이 실제이고 무엇이 대역인가

| 실제로 실행 | 대역 |
|---|---|
| bubblewrap 격리, 원장, Git, API·WebSocket, Chromium 화면 | AI 공급자 (`tests/stub_api.py`) |
| 설치된 Claude CLI와 Codex CLI | 모델 응답, 한도·과금 헤더 |
| 서버 강제 종료와 재시작 | ChatGPT 로그인 서버 |
| 로컬 소켓의 PostgreSQL | GitHub Actions (원격 빌드) |

## STEP 7에서 확인한 것

- 각 구독 CLI로 설계부터 확정까지. 유료 API 키 없이 구독 인증으로만 보냄
- 구현 도중 Claude 한도 → Codex가 이어받아 확정
- 둘 다 한도 → 기다리다 서버가 죽었다 켜져도 스스로 이어감
- 유료 추가 사용량 신호를 보면 멈추고 더 보내지 않음
- 로그인하지 않은 워커는 모의로 바꾸지 않고 거절
- 증거에 토큰·키 없음

## 검토에서 찾은 문제

STEP 7은 자동 보안 검토(3건), 독립 보안 검토(9건), 독립 흐름 검토(9건), 수정에 대한 재검토(4건)를 거쳤고 모두 고쳤다. 주요한 것:

- 먼저 본 한도 신호가 뒤이은 유료 사용 신호를 가렸다
- 유료 신호를 본 뒤에도 동시에 보낸 요청이 빠져나갈 수 있었다
- Codex가 대상 저장소의 `AGENTS.md`를 지시로 읽었다
- 비용을 모르는 유료 호출이 "추가 비용 없음"으로 표시됐다
- 승인해 다시 쓴 파일이 인계받은 워커에게 "거부됨"으로 전달됐다

재검토 뒤의 마지막 수정은 다시 독립 검토하지 않고 시험과 재현으로 확인했다.

## 미검증 (실제 계정이 필요)

| 항목 | 틀리면 |
|---|---|
| 구독 토큰이 중계를 거쳐 받아들여지는가 | `login_required` 또는 `provider_refused`로 멈춤 |
| 한도·추가 사용량 헤더의 실제 값 | 풀리는 시각을 모르거나 **유료 경고를 늦게 봄** |
| ChatGPT 쪽 크레딧 사용: 사용률 100%만 보고 멈춘다 | 헤더가 다르면 크레딧이 쓰일 수 있음. 계정 설정에서 끌 것 |
| ChatGPT 로그인, 토큰 갱신, 플랜 사용 권한 | 로그인 실패 |
| 플랜 API가 Codex의 요청 필드를 받는가 | `provider_refused` |
| 기본 모델 이름(`HN_MODEL`, `HN_CODEX_MODEL`) | 첫 호출에서 거절 |
| 긴 대화에서만 나오는 요청 항목 | 중계가 거절(안전한 쪽). 허용 목록에 더함 |
| 실제 모델의 파일 도구 사용, 검토의 JSON 형식 준수, 작업 품질 | 검토 `미확인`, 재작업 증가 |

## 그 밖의 한계

- **원인을 확정하지 못한 간헐 실패가 하나 있다.** 부하가 큰 PostgreSQL 전체 시험에서 `test_board_lists_what_needs_a_person`의 작업 취소 응답이 30초를 넘긴 적이 한 번 있다. 서버 오류는 기록되지 않았고, 같은 시험을 4개씩 동시에 18번 반복하고 전체를 다시 돌려서는 재현되지 않았다.
- `HN_WORKERS=2`로 두 검토를 동시에 돌리면, 유료 신호를 본 순간 이미 나간 요청이 한 건 있을 수 있다.
- Codex 워커는 `app-server`의 실험적 API(`experimentalApi`, `dynamicTools`)에 의존한다. Codex를 업데이트한 뒤에는 `./check.sh`부터 돌린다.
- 원격 Windows 워크플로와 C# 샘플은 한 번도 실행하거나 컴파일하지 않았다.
- Firefox, Safari, 실제 휴대전화, 화면 읽기 프로그램, 처음 쓰는 사람의 사용성은 확인하지 않았다.
- 여러 사람이 쓰는 컴퓨터에서의 사용은 가정하지 않았다(`hn-….localhost`는 `::1`로도 풀릴 수 있다).
- 확정한 실기 근거가 없어 단일 에이전트 대비 효율 비교는 결론을 내리지 않았다.
