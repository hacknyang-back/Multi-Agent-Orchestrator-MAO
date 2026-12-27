# 사용 안내

[README](../README.md) · [아키텍처](ARCHITECTURE.md) · [검증](VERIFICATION.md)

> 실제 Claude·ChatGPT 구독 계정 연동은 **아직 검증하지 않았습니다.** 모의 워커는 계정 없이 바로 쓸 수 있습니다.

`targets.toml`에 등록한 로컬 Git 저장소만 다룹니다. 기본 설정의 `demo`는 아래에서 만드는 연습 저장소입니다.

## 설치

Ubuntu 22.04 기준. sudo·전역 설치가 없습니다(`python3-venv`, `bwrap`, `git`은 미리 있어야 합니다). `uv`와 Python 3.12는 프로젝트의 `.tools/` 아래에만 둡니다.

```bash
./bootstrap.sh                                           # .tools/ 와 .venv/ 생성, uv.lock 대로 설치
.venv/bin/python -m hacknyang.demo_target ~/hn-poc-target  # 연습용 저장소(이미 있으면 건드리지 않고 중단)
```

PostgreSQL을 쓰거나 모든 시험을 돌리려면 항상 `./bootstrap.sh --extra postgres`로 실행하세요. 옵션 없이 실행하면 이미 설치한
PostgreSQL 패키지를 지웁니다. PostgreSQL로 전환해 둔 상태라면 서버가 시작되지 않습니다(데이터는 그대로이고, 옵션을 붙여 다시 실행하면 됩니다).

필요한 시스템 도구는 `bwrap`, `systemd-run --user`, `taskset`, `git`입니다. 격리 도구가 동작하지 않으면
서버는 작업 시작을 거절하며(503) 호스트에서 대신 실행하지 않습니다.

## 실행

```bash
.venv/bin/python -m hacknyang.api      # 서버 시작 (127.0.0.1:18720). 종료는 Ctrl-C
```

다른 터미널에서:

```bash
.venv/bin/hnctl start --target demo --task "한글과 영문을 보존하고 영문 대문자를 소문자로 바꾸는 slugify를 추가하라."
.venv/bin/hnctl board                            # 모든 프로젝트에서 지금 결정할 일과 진행 중인 작업(웹 첫 화면과 같은 자료)
.venv/bin/hnctl status <task-id>                 # 상태 · 현재 단계 · 다음 행동 · 대기 이유 · 마지막 오류 · 사용량
.venv/bin/hnctl watch <task-id> --after-seq 0    # 이벤트 실시간 보기. 끊겼으면 마지막 seq부터 이어 보기
.venv/bin/hnctl approvals <task-id>              # 승인 요청의 대상 경로·변경 요약 (최종 승인은 diff·시험 결과)
.venv/bin/hnctl deny <request-id> --reason "이 파일은 수정 대상에서 제외"
.venv/bin/hnctl approve <request-id>
.venv/bin/hnctl pause <task-id>
.venv/bin/hnctl resume <task-id>
.venv/bin/hnctl cancel <task-id>                 # 재개할 수 없음. 확정 커밋을 이미 만든 작업은 취소되지 않고, resume으로 마무리한다
.venv/bin/hnctl clean <task-id>                  # 실패로 끝난 작업이 남긴 작업 폴더 지우기. 기록은 남는다
.venv/bin/hnctl web [task-id]                    # 브라우저로 열 일회용 링크
```

### 큰 목표를 나눠 맡기기

목표를 적으면 아르콘이 먼저 **나눌지**를 정합니다. 나눌 필요가 없으면 지금까지처럼 한 줄로 갑니다. 추가 호출은 없습니다.
나누면 사람은 **나눈 계획**, 파일 쓰기, **합친 결과**를 승인합니다.

```bash
.venv/bin/hnctl start --target demo --task "큰 목표"              # 나눌 만하면 나눈다
.venv/bin/hnctl start --target demo --task "작은 일" --one-line    # 나누지 않는다
.venv/bin/hnctl status <task-id>                                  # 일마다 어디까지 왔는지
.venv/bin/hnctl resume <task-id>                                  # 멈춘 일과 그 일을 기다리던 일만 다시 한다
.venv/bin/hnctl resume <task-id> --partial                        # 끝난 일만 모아 승인받는다. '일부만 확정'으로 남는다
```

- **계획에 있는 것:** 일마다 할 일, 바꿀 곳, 끝났다는 기준, 먼저 끝나야 하는 일, 이 일만 확인할 시험 파일(있으면).
- **거절하는 계획:** 서로 물고 물리는 일, 없는 일을 기다리는 일, 8개를 넘게 나눈 계획, 바꿀 수 없는 곳(보호 경로)이나 폴더 밖을 적은 일. 까닭을 붙여 두 번까지 다시 쓰게 하고, 그래도 안 되면 `plan_rejected`로 멈춥니다.
- **일마다 작업 폴더가 따로입니다.** 맡은 곳 밖에 쓰려고 하면 묻지 않고 거절합니다(`SYS-PART`). 계획을 승인했다고 쓰기까지 승인한 것은 아닙니다. 쓰기는 지금처럼 하나씩 묻습니다.
- **함께 돌리는 수**는 기본 둘(`HN_PARTS`)입니다. 남은 메모리가 샌드박스 하나와 1GB를 더한 것보다 적으면 하나씩 돕니다.
- **하나가 실패하면** 그 일을 기다리던 일만 멈추고 나머지는 끝까지 갑니다. 그 뒤 목표는 `goal_incomplete`로 멈추고 무엇이 남았는지 적습니다.
- **합칠 때 부딪히면** 늦게 온 일을 다른 일의 결과 위에서 한 번 다시 합니다. 또 부딪히면 멈춥니다.
- **합친 결과로 시험, 정책 검사, 두 검토를 다시 합니다.** 최종 승인은 그 결과에 묶입니다. 깨지면 합친 자리에서 고칩니다.
- 나눠 맡은 일 하나만 멈추거나 취소할 수는 없습니다. 목표를 멈추거나 취소하면 모두 함께 멈춥니다.
- 끝난 일의 결과는 저장소의 `refs/hn-parts/<작업>`에 남습니다. 브랜치와 태그는 합친 결과에 하나씩만 생깁니다.

### 구독으로 쓰기 (실제 계정 미검증)

한 번만 로그인해 두면 됩니다. 서버를 다시 켤 필요는 없습니다.

```bash
claude setup-token                 # Claude: 공식 CLI가 1년짜리 구독 토큰을 만들어 준다
.venv/bin/hnctl login claude       # 그 토큰을 붙여 넣으면 ~/.config/hacknyang/claude.token(0600)에 저장
.venv/bin/hnctl login codex        # ChatGPT: 나온 주소를 브라우저에서 열어 허용. 사용량은 내 ChatGPT 구독에서 나간다
.venv/bin/hnctl workers            # 쓸 수 있는 워커와 지금 한도
.venv/bin/hnctl start --target demo --task "…" --worker claude     # 또는 codex
.venv/bin/hnctl resume <task-id> --worker codex                    # 멈춘 작업을 다른 구독에 이어서 맡기기
.venv/bin/hnctl logout claude|codex
```

**로그인한 뒤 두 계정의 유료 추가 사용량을 끄세요.** Claude는 claude.ai 설정의 사용량에서 추가 사용량을, ChatGPT는 chatgpt.com/settings/usage에서 크레딧 자동 충전을
확인합니다. MAO는 유료 신호를 보면 멈추지만, 결제 자체를 막을 수 있는 곳은 계정 설정뿐입니다.

| 한도에 닿으면 (`policy.toml`의 `on_limit`) | 동작 |
|---|---|
| `switch` (기본) | 로그인해 둔 다른 구독 워커가 요구사항, 계획, 지금까지의 승인과 변경을 넘겨받아 이어간다. 맡을 워커가 없으면 가장 먼저 풀리는 시각까지 기다린다 |
| `wait` | 공급자가 알려 준 시각까지 기다렸다 하던 세션에서 이어간다 |
| `ask` | 멈추고 사람에게 묻는다 |

- 기다리는 시각은 원장에 있어서 서버를 다시 켜도 이어집니다. 풀리는 시각을 모르면 추측하지 않고 사람에게 묻습니다. 멈춤을 누르면 자동 재개가 꺼집니다.
- `worker_order`에는 구독 워커만 적을 수 있습니다. 유료 API를 적으면 정책이 적용되지 않습니다.
- 계정에 추가 사용량이 켜져 있으면 Claude가 한도 경고를 보내는 순간, 유료로 넘어가기 전에 멈춥니다. 유료로 처리된 응답을 보면 그 뒤의 요청을 보내지 않고 `paid_credit`으로 멈춥니다.
- 구독 호출은 예산에 넣지 않고 토큰 수만 남깁니다.
- 본인이 본인 구독으로 쓰는 개인용 도구입니다. 다른 사람의 로그인을 받아 서비스하는 용도가 아닙니다. 각 공급자의 최신 이용 정책을 확인하고 쓰세요.

다른 워커(예: 로컬 LLM)를 더하려면 `workers.py`에 한 줄, `relay.py`에 공급자 규칙 하나, 필요하면 러너 하나를 추가합니다. Responses API를 말하는 로컬 서버라면
`codex_runner`를 그대로 쓰고 중계의 목적지만 루프백으로 고정하면 됩니다. 흐름, 승인, 복구, 화면은 고치지 않습니다.

### 브라우저에서 쓰기

`hnctl web`이 출력한 링크를 60초 안에 브라우저에서 엽니다. 링크는 한 번만 쓸 수 있고, 연결하면 4시간 동안 유지됩니다.
서버를 다시 시작해도 연결은 남습니다. 모든 연결을 끊으려면 서버를 끄고 `data/token`을 지운 뒤 다시 시작하세요.

- 첫 화면은 **결정할 일**(승인 요청, 멈춘 작업, 비용 확인, 원격 빌드 승인), 진행 중인 작업, 프로젝트 순서입니다. 화면을 보고 있는 동안 5초마다 갱신하고, 탭 제목에도 건수가 보입니다.
- 프로젝트를 고르고 요청을 적으면 작업이 시작됩니다. 두 번 눌러도 하나만 만들어집니다.
- 작업 화면 맨 위의 검은 띠(지휘석)가 지금 상황과 내가 할 일을 한 문장으로 말합니다.
- **누가 무엇을 하고 있나**는 실행 순서대로 본 진행표입니다. 표식의 모양은 누구의 일인지(원: 에이전트, 사각: 엔진, 방패: 나), 검은 줄은 지금 일하는 쪽, 호박색 줄은 내 차례입니다. 재작업을 시작하면 앞 회차의 결과는 '앞 회차'로 내려갑니다.
- 거절하려면 사유를 적어야 합니다. 사유는 워커에게 전달됩니다.
- 연결이 끊기면 위쪽에 표시되고 자동으로 다시 붙어, 마지막으로 받은 기록 다음부터 이어집니다.
- 다른 컴퓨터에서 보려면 SSH로 포트를 같은 번호로 넘기세요: `ssh -L 18720:127.0.0.1:18720 <이 컴퓨터>`

주소가 `127.0.0.1`이 아니라 `hn-….localhost`인 이유: 쿠키는 포트를 구분하지 않아서 `127.0.0.1`에 심으면 같은 컴퓨터의 다른
웹 서비스에도 전송됩니다. `*.localhost`는 브라우저가 항상 이 컴퓨터로 연결하는 이름입니다.

### 고양이 사무실

위쪽의 **사무실**(`#/office`)을 누르면 모든 프로젝트의 진행을 한 그림에서 봅니다. 상태를 바꾸는 화면이 아니라 원장의 기록을 보여 주는 화면이고, 파일 쓰기와 최종 승인만 그 자리에서 결정할 수 있습니다.

| 냥이 | 맡는 일 | 냥이 | 맡는 일 |
|---|---|---|---|
| 아르콘 | 지휘, 통합 판정, 수정 계획, 최종 승인 요청 | 볼트 | 커밋과 태그 |
| 네오 | 설계 | 스냅 | 검증 증거 |
| 프롬프트 · 독 · 큐브 | 구현(작업을 만든 순서대로 돌아가며) | 아틀라스 | 새 요청 받기 |
| 스카우트 | 시험 | 레스큐 | 한도에 걸린 일을 다른 워커로 이어받기 |
| 이지스 | 정책 검사 | 액세스 | 원격 빌드 |
| 루페 · 센티넬 | 코드 리뷰 · 요구사항 검증 | 마에스트로 · 트레이스 · 프리즘 · 플로우 | 대기조 |
| | | 노아 | 제품 준비 중 |

- 냥이는 역할을 보여 주는 이름이지 워커가 아닙니다. 실제로 일하는 워커(Claude, Codex, 모의)는 냥이에 마우스를 올리면 나옵니다.
- 프롬프트, 독, 큐브, 스카우트, 루페, 이지스는 걸어 다닙니다. 일을 맡으면 네오에게 가서 **지식 구슬**을 받아 자리로 돌아오고, 파일을 쓰려면 **내 책상 앞**에 와서 답을 기다립니다. 나머지는 자리에서 일합니다.
- 냥이가 걷는 동안 실제 작업이 기다리는 것은 아닙니다. 도착하기 전에 답해도 됩니다. 그러면 냥이는 오던 길에서 돌아섭니다.
- 구슬의 색은 진행판 쪽지의 색과 같아 어느 작업의 일인지 알 수 있습니다. 네오의 머리 위 지식 그물은 점 셋에서 시작해, 지금 화면에 있는 작업에서 단계가 하나 끝날 때마다 점이 하나씩, 열다섯까지 이어집니다. 네오를 가리키면 모든 냥이에게 빛줄기가 이어집니다.
- 엔진은 몇 밀리초 만에 여러 단계를 지나기도 하므로 장면은 알아볼 수 있는 빠르기로 차례로 보여 줍니다. 밀리면 빨라집니다. **결정할 일은 밀리지 않고 바로 나옵니다.**
- 여러 작업이 돌면 그림 옆의 단추로 어느 작업의 단계를 볼지 고릅니다. 사무실 그림에는 모두 함께 나옵니다.
- 끝난 작업은 "지난 작업 다시 보기"나 작업 화면의 "사무실에서 다시 보기"로 처음부터 재생합니다. 기다린 시간은 줄여서 보여 줍니다.
- "움직임 줄이기"를 누르거나 운영 체제에서 동작 줄이기를 켜면 그림은 멈추고 상태만 바뀝니다. 냥이는 걷지 않고 있을 곳에 바로 있습니다. 같은 내용이 아래 냥이 목록에 글로도 나옵니다.

### 두 가지 독립 검토

시험을 통과한 결과물은 **코드 리뷰**와 **요구사항 검증**을 각각 받습니다. 두 역할은 같은 변경 해시의 읽기 전용 사본, 요구사항,
diff, 시험 출력만 받고 서로의 결론은 보지 못합니다. 한쪽이 실패하거나 시간을 넘기면 `미확인`으로 남고, 의견이 갈리면 최종
승인 화면 맨 위에 표시됩니다. 검토 결과만으로 확정하지 않습니다. 확정은 항상 사람이 합니다.
고쳐야 할 지적이 나오면 정책에 정한 조건과 횟수 안에서만 자동으로 다시 고칩니다(아래 "통합 판정과 재작업").

### 여러 프로젝트

- 작업은 **프로젝트마다 하나씩** 차례로 돕니다. 프로젝트끼리는 번갈아 돌아서, 한 곳에 쌓인 작업이 다른 프로젝트를 막지 않습니다.
- 동시에 도는 작업은 기본 하나입니다. 승인을 기다리는 작업도 자리를 차지합니다. 메모리에 여유가 있으면 서버를 `HN_WORKERS=2`로 시작하세요.
  서로 다른 프로젝트의 작업 둘을 함께 돌리고, 한 작업 안에서는 두 검토를 동시에 돌립니다. 에이전트 샌드박스는 어느 때나 이 수를 넘지 않습니다.
- 첫 화면과 `hnctl board`는 프로젝트마다 결정할 일, 진행 중, 순서 대기, 한도 대기가 몇 건인지 보여 줍니다. 프로젝트 화면의 목록은 보고 있는 동안 스스로 새로워집니다.
- `targets.toml`의 한 칸이 잘못되면 그 프로젝트만 쓸 수 없고 까닭이 표시됩니다. 파일 전체를 읽을 수 없으면 고칠 때까지 요청을 까닭과 함께 거절합니다.

기본 데모(Fake 워커)의 흐름: 설계 → `NOTES.md` 쓰기 요청(거부해 보세요) → `src/textkit/slugify.py` 쓰기 요청(승인)
→ 격리 샌드박스에서 `pytest` → 최종 승인 요청 → 승인하면 연습 저장소에 브랜치 `hn/<task-id>`와 태그 `hn-<task-id>`가
정확히 하나씩 생깁니다. `main`에는 병합하지 않습니다.

```bash
git -C ~/hn-poc-target log --all --oneline --decorate
```

### 상태와 복구

| 상태 | 뜻 | 다음 행동 |
|---|---|---|
| `queued` / `running` | 순서 대기 · 실행 중 | `watch` |
| `waiting_approval` | 도구 승인 또는 최종 승인 대기 | `approvals` → `approve` / `deny` |
| `stopped` | 멈춤. 이유는 `status`에 표시 | `resume` 또는 `cancel` |
| `succeeded` / `cancelled` / `failed` | 종료 | — |

- **서버가 죽었다면** 다시 시작한 뒤 `hnctl status <task-id>`를 봅니다. 실행 중이던 작업은 `stopped (server_restart)`가
  되고 끊긴 도구 승인 요청은 무효화됩니다. `hnctl resume`으로 같은 세션에서 이어갑니다. 자동으로 재개하지 않습니다.
- **최종 승인 대기 중에 죽었다면** 요청이 그대로 남아 있습니다. 재시작 뒤 그 요청을 승인하면 됩니다.
- **승인 직후·Git 작업 도중 죽었다면** `resume` 하면 실제 브랜치·태그를 대조해 남은 동작만 수행합니다(재승인 없음).
  커밋이 이미 만들어졌으면 `cancel`은 거절됩니다. 저장소에 커밋이 있는데 "취소됨"으로 남기지 않기 위해서입니다.
- **승인을 기다리는 동안 워커가 죽었다면**(메모리 부족 등) `stopped (runner_exit)`가 되고 그 요청은 무효화됩니다. `resume` 하면 같은 쓰기를 다시 묻습니다.
- 사람이 답하는 데 걸린 시간은 단계 제한 시간(`step_timeout_s`)에 넣지 않습니다. 답을 기다리는 한도는 `approval_ttl_s`입니다.
- `stopped` 이유 예: `user_pause`, `server_restart`, `runner_exit`(워커가 답을 마치지 못하고 끝남), `approval_timeout`(30분), `session_missing`, `worktree_missing`,
  `usage_limit`(구독 한도. 시각을 알면 스스로 이어감), `paid_credit`, `login_required`, `git_error`, `step_timeout`, `test_infra_error`, `no_tests`(돌릴 시험이 하나도 없음), `record_failed`(디스크가 차는 등으로 기록하지 못하고 멈춤), `budget_exhausted`, `cost_unknown`(비용을 받지 못한 호출 뒤 다음 유료 호출 보류). `failed` 이유: `rework_limit`, `unapproved_change`.
  나눠 맡은 목표: `goal_incomplete`(끝나지 않은 일이 있음), `plan_rejected`(쓸 수 있는 계획이 나오지 않음), `merge_conflict`(다시 해도 부딪힘), `goal_stopped`(목표가 멈춰 함께 멈춘 일). 일부만 확정한 목표는 `succeeded (goal_partial)`이고 빠진 일이 화면과 증거에 남습니다.
- **새 판이 원장의 모양을 바꾸기 전에** 원장과 그래프의 사본을 `data/backup-v<옛 번호>-<시각>/`에 만들고, 첫 화면과 `hnctl board`가 한 번 알립니다. 사본을 만들지 못하면 원장에 손대지 않고 서버를 켜지 않습니다. 이전 판으로 돌아가는 방법:

  ```bash
  # 서버를 끈 뒤. 지금 원장을 지우지 말고 옆으로 옮긴다(-wal 파일이 남아 있으면 옛 원장에 섞인다)
  mkdir data/after-upgrade && mv data/hacknyang.db* data/checkpoints.db* data/after-upgrade/
  cp data/backup-v7-<시각>/*.db data/
  git switch --detach v0.4.0 && ./bootstrap.sh
  ```

  올린 뒤의 기록은 옛 판에서 보이지 않습니다. 올린 뒤 만든 커밋과 태그는 저장소에 그대로 있습니다. PostgreSQL을 쓰고 있었다면 이 방법을 쓰지 않습니다(사본은 읽어 볼 수 있는 SQLite 파일입니다).

### PostgreSQL로 옮기기 (선택)

기본은 SQLite이고, 혼자 쓰는 동안은 그대로 충분합니다. 옮기려면 **비어 있는 전용 데이터베이스**(UTF8)가 필요합니다.
다른 테이블이 있는 데이터베이스는 거절합니다.

```bash
./bootstrap.sh --extra postgres                         # 클라이언트 패키지를 .venv에만 설치
# 접속 정보 한 줄(예: host=… dbname=… user=… password=…)을 편집기로 적고 chmod 600. 명령줄에 비밀번호를 쓰지 마세요
# 서버를 끈 뒤
.venv/bin/python -m hacknyang.db to-postgres --dsn-file <파일>
.venv/bin/python -m hacknyang.db status                 # 지금 쓰는 DB
.venv/bin/python -m hacknyang.db rollback               # SQLite 원본으로 되돌리기
```

- **이관**: 두 SQLite 파일의 사본을 만들고 새 스키마에 복사한 뒤 행 수, 내용, 상태, 승인, 이벤트 순서, 다음 seq, 그래프 위치를
  모두 대조합니다. 전부 같을 때만 `data/postgres.json`을 써서 전환합니다. 그 전에 무엇이 실패하든 SQLite를 계속 씁니다.
  대조표는 `data/backup-<시각>/report.json`에 남습니다. 승인을 기다리던 작업은 이관 뒤 그대로 답할 수 있습니다.
- **복귀**: 전환 당시의 SQLite 원본으로 돌아갑니다. 전환 뒤의 기록은 `data/backup-<시각>/after-switch-<시각>.db`와
  PostgreSQL 스키마에 남습니다. 전환 뒤 실행되거나 결정된 작업은 원본에서 `cancelled(db_rollback)`로 끝내고 다시 실행하지
  않습니다. 이미 만든 커밋과 태그는 그대로입니다. 손대지 않은 작업은 이어갈 수 있습니다.
- PostgreSQL 연결이 끊기면 서버가 스스로 끝납니다. SQLite로 몰래 돌아가지 않습니다. 연결을 되살리고 다시 시작하세요.
  영영 읽을 수 없으면 `rollback --offline`으로 되돌립니다. 이때는 끝나지 않은 작업을 모두 종료 처리합니다.
- `data/postgres.json`을 직접 지우지 마세요. 이미 끝낸 작업을 원본이 다시 실행하려 할 수 있습니다.
- `data/backup-*`, 이전 스키마, `db_rollback`으로 끝낸 작업의 폴더(`data/worktrees/<작업 ID>`)는 자동으로 지우지 않습니다.

## 검증

```bash
./check.sh                           # 자동 시험 전체 (다섯 묶음 동시 실행, 유료 호출 0회)
.venv/bin/python evidence.py --step 7   # 시험 전체 + 흐름 재현과 판정 → ~/hn-evidence/poc7/<run-id>/
```

브라우저 시험은 설치된 Chromium을 씁니다(`HN_CHROMIUM`으로 지정, 없으면 `chromium` 명령이나 `~/.cache/ms-playwright`).
찾지 못하면 건너뛰고 `SKIPPED`로 표시합니다.

이관 시험은 개발용 의존성인 `postgresql-binaries`(Python 3.12 이상)로 임시 폴더에 PostgreSQL을 띄웁니다. TCP 포트를 열지 않고
끝나면 지웁니다. 클라이언트 패키지(`./bootstrap.sh --extra postgres`)가 없으면 건너뛰고 `SKIPPED`로 표시합니다. `HN_TEST_PG=1 ./check.sh`는 나머지 시험을 PostgreSQL 위에서 다시 돌립니다.

`evidence.py`는 전용 서버를 띄워 거부·승인·서버 강제 종료·재개·취소와 브라우저 화면을 재현하고 기대값·실제값·판정을
`summary.md`에 남깁니다. `tests/test_claude.py`와 `tests/test_workers.py`는 실제 Claude Agent SDK·번들 CLI와 설치된 Codex CLI를 샌드박스에서 실행하되
API는 로컬 스텁(`tests/stub_api.py`)이고 인증은 더미입니다. ChatGPT 로그인은 로컬 대역으로만 시험합니다(`tests/test_chatgpt.py`). **이 시험들의 통과는 실기 통과가 아닙니다.**

## 격리

- 워커와 시험은 각각 별도 샌드박스에서 실행합니다: 사용자 네임스페이스, 읽기 전용 루트, `/tmp`만 tmpfs,
  capability 0, no-new-privileges, 네트워크 없음, 메모리·프로세스 수 제한, CPU 1코어 고정.
- 보이는 것은 작업별 worktree(`/work`), 세션 디렉터리(`/session`, 워커만. 검토 역할은 역할마다 따로), 읽기 전용 Python 환경뿐입니다.
  호스트 홈·본 저장소 `.git`·엔진 DB·다른 작업은 보이지 않습니다.
- 설계 단계는 `/work`가 읽기 전용이고, 검토 역할은 작업 폴더가 아니라 승인 대상의 읽기 전용 사본을 봅니다. 시험은 승인·커밋될 tree SHA를 그대로 꺼낸 사본에서 실행합니다.
- 쓰기는 요청별 승인, `tests/` 등 보호 경로와 폴더 밖 경로·심볼릭 링크 우회는 사람에게 묻지 않고 거부합니다.
- 확인 방법: `.venv/bin/python -m pytest tests/test_sandbox.py tests/test_units.py -q`

## 유료 API 실행(선택) — 아직 검증되지 않음

구독 대신 Claude API로 실행하는 선택 기능입니다(`claude-api`). 사람이 작업마다 직접 고를 때만 쓰며, 아래가 **모두** 충족될 때만 일어납니다. 하나라도 빠지면 모의로 바꾸지 않고 거절합니다(412).

1. 사용자가 해당 작업의 실기와 예산을 승인했다.
2. 전용 API 키가 본인 소유 0600 파일에 있다. 기본 위치 `~/.config/hacknyang/anthropic.key` (`HN_KEY_FILE`로 변경).
   계정 로그인·`~/.claude`·다른 제품의 키는 쓰지 않습니다.
3. 서버를 `HN_LIVE=1`로 시작했다: `HN_LIVE=1 HN_MODEL=<모델 ID> .venv/bin/python -m hacknyang.api`
4. 요청에 `--live`를 붙였다: `hnctl start --target demo --task "…" --worker claude-api --live` (재개도 `hnctl resume <id> --live`)

### 인증정보가 있는 곳

| 워커 | 파일(본인 소유 0600) | 샌드박스 안 | 공급자로 나가는 길 |
|---|---|---|---|
| Claude 구독 | `claude.token` | 공식 CLI 프로세스의 환경에만. 공식 CLI가 스스로 인증하게 되어 있어서 생긴 유일한 예외 | `api.anthropic.com/v1/messages` |
| ChatGPT 구독 | `chatgpt.json` | 없음. 호스트의 중계가 붙이고 갱신 | `api.openai.com/v1/responses` |
| Claude API | `anthropic.key` | 없음. 호스트의 중계가 붙임 | `api.anthropic.com/v1/messages` |

`~/.claude`와 `~/.codex`의 로그인은 읽지 않습니다.

API 키는 호스트의 중계 프로세스만 읽습니다. 워커 샌드박스는 네트워크가 없고 중계 소켓 하나만 보며, 중계는
`api.anthropic.com`의 `/v1/messages`로만, 설정된 모델로만 전달합니다. 작업당 소프트 예산은 1 USD이고 남은 예산만
다음 호출에 배정합니다. 비용을 받지 못한 호출이 있으면 `hnctl settle`로 금액을 적을 때까지 다음 유료 호출을 보류합니다. 비용은 SDK 추정치이며 실제 청구액을 보장하지 않습니다.

## 환경 변수 (서버)

| 변수 | 기본값 | 뜻 |
|---|---|---|
| `HN_LIVE` | `0` | `1`일 때만 유료 API 허용. 구독 워커와는 무관 |
| `HN_AUTH_DIR` | `~/.config/hacknyang` | 로그인 파일을 두는 폴더 |
| `HN_CODEX_MODEL` | `gpt-6.2-sol` | ChatGPT 구독 워커의 모델. 설치된 Codex가 아는 이름이어야 한다 |
| `HN_LIMIT_MARGIN` | `60` | 한도가 풀리는 시각 뒤로 더 기다리는 시간(초) |
| `HN_PORT` | `18720` | 루프백 포트. 호스트는 `127.0.0.1` 고정 |
| `HN_DATA` | `./data` | 원장·체크포인트·토큰·worktree·세션 (Git 제외, 0700) |
| `HN_TARGETS` | `./targets.toml` | 대상 저장소 목록 |
| `HN_KEY_FILE` | `~/.config/hacknyang/anthropic.key` | 유료 API 전용 키 파일 |
| `HN_MODEL` | `claude-sonnet-5-5` | Claude 모델(구독과 API 공통) |
| `HN_WORKERS` | `1` | 동시에 도는 작업 수이자 에이전트 샌드박스 수. `2`면 서로 다른 프로젝트의 작업 둘이, 또는 한 작업의 두 검토가 겹쳐 돈다. 유료 API의 검토도 겹친다(예산은 호출마다 미리 예약) |
| `HN_PARTS` | `2` | 목표 하나에서 함께 돌리는 일의 수(1~8). 메모리가 모자라면 스스로 줄인다 |
| `HN_STEP_TIMEOUT` | `900` | 에이전트 단계 1회의 시간 상한(초) |
| `HN_APPROVAL_TTL` | `1800` | 도구 승인 만료(초) |
| `HN_FAKE_SCENARIO` | `demo` | Fake 시나리오: `demo` / `rework` / `always_fail` / `hostile` / `review_conflict` / `review_error` / `review_hang` / `review_slow` / `limit` / `limit_unknown` |
| `HN_STUB_UPSTREAM`, `HN_STUB_CODEX` | (없음) | 시험 전용. 루프백 스텁 API 주소. 설정하면 실제 인증 파일을 읽지 않음 |

API 토큰은 최초 실행 시 `data/token`(0600)에 생성되고 `hnctl`이 읽어 헤더로만 보냅니다. 보내기 전에 상대가 같은
토큰을 아는 서버인지 먼저 확인합니다.

## 정책

공통 규칙과 프로젝트별 예외는 `policy.toml`에 적고, 적용해야 효력이 생긴다. 작업은 시작·재개할 때의 정책 버전에 고정되며,
정책이 바뀌면 변경 직전에 다시 판정한다.

```
hnctl policy check                                   # 문법·범위 검사와 달라지는 점
hnctl policy apply                                   # 새 버전으로 적용
hnctl policy history / hnctl policy rollback <번호>   # 이력과 복귀
hnctl policy show --target demo-b                    # 프로젝트에 실제로 적용되는 규칙과 예외
hnctl policy explain --target demo --path .env       # 미리 판정
python -m hacknyang.demo_target ~/hn-poc-target-b    # 연습 프로젝트 B 만들기
.venv/bin/python evidence.py --step 3                # 증거 수집
```

## 통합 판정과 재작업

시험·정책 검사·두 검토의 결과로 확정 요청, 재작업, 사람 판단, 보류 가운데 하나를 고른다. 설정은 `policy.toml`의 `[settings]`에 있다.

| 설정 | 기본 | 뜻 |
|---|---|---|
| `max_rework` | 2 | 작업 전체의 재작업 횟수(0~5). 사람의 요청도 같이 센다 |
| `rework_on` | test, policy, review | 자동으로 다시 고치게 할 실패 |
| `review_severity` | high | 이 심각도 이상만 고쳐야 할 지적으로 본다 |
| `on_conflict` | probe | 검토가 엇갈릴 때: 재현 시험(probe), 사람(ask), 수정(rework) |
| `final_gate` | warn | 풀리지 않은 검토가 있을 때 최종 승인 허용 여부(warn, strict) |

```
hnctl rework <request-id> --reason "무엇을 고칠지"   # 최종 승인 대신 다시 고치게 하기
```

## 예산, 증거, 재검증

유료 호출은 시작하기 전에 예상액을 예약하고, 끝나면 세션 누적액이 늘어난 만큼만 정산한다. 비용을 받지 못한 호출이 있으면
금액을 확인해 적을 때까지 그 작업의 다음 유료 호출과 재개를 막는다. 금액은 SDK 추정치이며 청구서가 아니다.
설정: `budget_usd`(작업), `project_budget_usd`(프로젝트 누적, 0이면 끔), `call_usd`(호출 하나), `alert_at`(경보점).
나눠 맡은 일의 비용은 모두 목표의 상한에 더합니다. 옆 일이 예산을 잡아 두고 있으면 그 호출이 정산될 때까지 기다리고(`budget_wait`), 정말 다 썼을 때만 멈춥니다.

```
hnctl status <task>                    # 예산, 시간(실행·승인 대기·멈춤), 에이전트별 시간·호출·토큰, 재작업, 사람의 개입
hnctl settle <call-id> --usd 0.12      # 받지 못한 비용 적기
hnctl evidence <task>                  # 결과별 통과·실패·미검증·평가 후 변경
hnctl verify <task>                    # 확정한 뒤 달라진 내용을 시험부터 다시 검증. 검토는 그 작업의 워커가 한다(--worker로 변경, 유료 API는 --live 필요)
python -m hacknyang.compare --template # 효율 비교 양식. 조건이 다르거나 모의 값이면 결론을 유보한다
```

확정할 때마다 `data/evidence/<task>/`에 `manifest.json`과 `report.md`가 생기고, 그 해시는 원장에 남는다.

## 원격 Windows 빌드 (모의 공급자, 실제 실행 미검증)

확정한 커밋 하나를, `remote.toml`에 적힌 저장소의 검증된 워크플로로, 사람이 승인한 뒤 한 번만 요청한다. 배포 설정은 **모의 공급자**라
외부로 아무것도 보내지 않으며, 모의 결과는 검증 근거로 쓰지 않는다.

```
hnctl remote plan <task> --profile dotnet-console   # 보낼 내용, 자원, 권한을 보여 준다(외부 호출 없음)
hnctl remote approve <run>                          # 한 번 보내고 추적한다. 다시 눌러도 다시 보내지 않는다
hnctl remote list <task>
hnctl remote cancel <run>                           # '취소 요청함'은 원격 확인 전이고, 확인되면 '취소됨'이 된다
hnctl remote check|abandon <run>                    # 미확인 요청을 다시 찾거나, 직접 확인한 뒤 닫는다
```

응답을 받지 못하면 다시 보내지 않고 요청 ID로 외부 실행을 찾는다. 찾지 못하면 '미확인'으로 멈춘다. 엔진은 커밋이나 워크플로를 push하지 않는다.
받은 산출물은 `data/remote/<run>/`에 두고 계약(저장소·워크플로·실행·커밋·이름·크기·해시)과 대조할 뿐 실행하지 않는다. 서명은 하지 않는다.

실제 GitHub에 연결하려면 사용자가 다음을 직접 해야 한다.
1. 전용 연습 저장소를 정하고 `remote.toml`의 `provider = "github"`, `repo`를 바꾼다.
2. 그 저장소의 기본 브랜치에 `remote/hn-build.yml`을 `.github/workflows/hn-build.yml`로 올리고, 빌드할 커밋도 직접 push한다.
3. 그 저장소 하나에만 Actions 읽기·쓰기, Contents 읽기 권한이 있는 토큰을 0600 파일로 둔다.
4. `remote.toml`의 `[connection]`에 승인한 사람과 날짜를 적고 서버를 `HN_REMOTE=1`로 시작한다.
