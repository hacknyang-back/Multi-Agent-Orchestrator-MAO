# HackNyang MAO · Archon · 아르콘

**하나의 목표를 여러 작업으로 나누고 결과를 다시 검토합니다.**

[소스 받기 v0.5.0](https://github.com/hacknyang-back/Multi-Agent-Orchestrator-MAO/releases/tag/v0.5.0)　·　Ubuntu 22.04　·　[English](README.en.md)

**빠른 시작**　태그의 소스를 받아 필수 도구를 확인한 뒤 일반 계정으로 bootstrap.sh를 실행합니다.

모의 작업자에게 같은 작업을 순차와 병렬로 배정해 대기 시간과 결과 병합을 비교하세요.

<p align="center"><img src="docs/images/office.webp" width="620" alt="HackNyang MAO · Archon · 아르콘 — 하나의 목표를 여러 작업으로 나누고 결과를 다시 검토합니다."></p>

<details>
<summary><strong>설치 파일과 SHA-256</strong></summary>

#### [v0.5.0](https://github.com/hacknyang-back/Multi-Agent-Orchestrator-MAO/releases/tag/v0.5.0) · 2026-12-27 UTC

[태그 소스](https://github.com/hacknyang-back/Multi-Agent-Orchestrator-MAO/tree/2c4862e682a8ddfa3af5266c4c690411032bb66d) · 별도 설치 파일과 공식 파일 SHA-256 미제공

</details>

<details>
<summary><strong>검증 결과와 한계 · 개발 기록</strong></summary>

모의 작업 4건은 직렬 84초·두 개씩 51초였습니다. 실제 구독 계정의 한도와 응답 속도는 확인하지 않았습니다.

[설치·사용](https://github.com/hacknyang-back/Multi-Agent-Orchestrator-MAO/blob/2c4862e682a8ddfa3af5266c4c690411032bb66d/README.md) · [검증](https://github.com/hacknyang-back/Multi-Agent-Orchestrator-MAO/blob/2c4862e682a8ddfa3af5266c4c690411032bb66d/docs/VERIFICATION.md) · [개발 기록](https://github.com/hacknyang-back/Multi-Agent-Orchestrator-MAO/blob/2c4862e682a8ddfa3af5266c4c690411032bb66d/CHANGELOG.md) · [계획·남은 검증](https://github.com/hacknyang-back/Multi-Agent-Orchestrator-MAO/blob/2c4862e682a8ddfa3af5266c4c690411032bb66d/NEXT.md)

</details>

---

> **상세 사용법과 개발 기록**

<div align="center">
  <img src="docs/images/hero.webp" width="820" alt="HackNyang MAO 공식 마스코트 아르콘(Archon): 금색 왕관을 쓰고 지휘봉을 든 턱시도 고양이가 사무실의 빨간 단상에 서 있다">
  <h1>HackNyang MAO</h1>
  <p><strong>Multi-Agent Orchestrator · Archon(아르콘)</strong></p>
  <p>AI 에이전트가 설계하고, 고치고, 검토합니다. <b>무엇을 바꿀지는 사람이 결정합니다.</b></p>
  <p>한국어 · <a href="README.en.md">English</a></p>
  <p>
    <img src="https://img.shields.io/badge/version-0.5.0-d4af37" alt="버전 0.5.0">
    <img src="https://img.shields.io/badge/Ubuntu-22.04_LTS-E95420?logo=ubuntu&logoColor=white" alt="Ubuntu 22.04 LTS">
    <img src="https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white" alt="Python 3.12">
    <img src="https://img.shields.io/badge/bind-127.0.0.1-555" alt="루프백 전용">
    <img src="https://img.shields.io/badge/real_accounts-unverified-b45309" alt="실제 계정 미검증">
  </p>
  <p><a href="#화면">화면</a> · <a href="#어떻게-동작하나">구조</a> · <a href="#빠른-시작">빠른 시작</a> · <a href="#안전-원칙">안전 원칙</a> · <a href="#검증과-한계">검증·한계</a> · <a href="#문서">문서</a></p>
</div>

> [!WARNING]
> **초기 버전(0.x)입니다. 실제 Claude·ChatGPT 구독 계정 연동은 아직 검증하지 않았습니다.**
> 구독 워커는 설치된 공식 CLI를 **로컬 대역(stub) 서버**에 연결해서만 시험했습니다. 실제 로그인, 실제 모델 응답, 실제 한도·과금 신호는 확인한 적이 없습니다.
> 모의 워커로는 계정 없이 전체 흐름을 바로 써 볼 수 있습니다.

## 무엇을 하는가

작은 저장소에 기능 하나를 요청하면 **설계 → 구현 → 독립 시험 → 정책 검사 → 두 가지 독립 검토 → 통합 판정 → 사람의 최종 승인 → 로컬 커밋·태그**까지 한 경로로 진행합니다.
**큰 목표는 아르콘이 작은 일로 나눠** 서로 기다릴 필요가 없는 것끼리 여러 에이전트에게 함께 맡기고, 합친 결과를 다시 시험해 한 번에 확인받습니다.
브라우저와 터미널(`hnctl`) 어느 쪽으로도 같은 작업을 다룹니다.

| | |
|---|---|
| **사람이 결정** | 파일 쓰기는 요청마다 승인·거부하고, 거부 사유는 에이전트에게 전달됩니다. 확정은 항상 사람이 합니다. |
| **나눠서 함께** | 나눈 계획과 합친 결과를 사람이 승인합니다. 일마다 작업 폴더가 따로이고, 맡은 곳 밖은 쓸 수 없습니다. 하나라도 빠지면 "완료"라고 하지 않고 무엇이 남았는지 말합니다. |
| **구독 우선** | Claude·ChatGPT 구독의 공식 도구를 씁니다. 유료 API나 추가 크레딧으로 **자동 전환하지 않습니다.** |
| **한도 대응** | 구독 한도에 닿으면 다른 구독 워커가 넘겨받거나, 풀릴 때까지 기다렸다 스스로 이어갑니다. |
| **격리** | 워커와 시험은 네트워크가 없는 별도 샌드박스에서 돕니다. 격리할 수 없으면 실행하지 않습니다. |
| **복구** | 멈췄다 이어가고, 서버가 죽어도 원장을 근거로 같은 작업을 계속합니다. 커밋과 태그는 한 번만 만듭니다. |
| **증거** | 어떤 결과물을 어떤 시험·검토·승인으로 확정했는지 해시와 함께 남깁니다. |

## 화면

### 고양이 사무실

지금 무슨 일이 벌어지는지 HackNyang 냥이들이 보여 줍니다. [홈페이지](https://hacknyang-back.github.io)의 첫 화면과 같은 사무실, 같은 냥이입니다. 아르콘이 지휘봉을 흔들면 맡은 냥이가 일어나 네오에게서 지식 구슬을 받아 오고, 파일을 쓰려면 내 책상 앞으로 와서 답을 기다립니다. 시험이 실패하면 땀을 흘리고, 구독 한도에 걸리면 잠들고 레스큐가 이어받습니다.
**움직임은 모두 실행 원장의 기록에서 나옵니다.** 기록에 없는 일은 보여 주지 않고, 승인과 거절도 그 자리에서 합니다. 끝난 작업은 처음부터 다시 볼 수 있습니다. 진행 중인 작업이 하나도 없을 때는 냥이들이 가끔 책장에 다녀옵니다. 그때는 구슬도 말풍선도 없고, 냥이 목록에도 "책장에 다녀오는 중"이라고 적습니다.

![고양이 사무실: 방 여덟 개에 고양이 20마리가 있는 사무실 그림. 독은 별 모자를 쓴 네오 앞에서 구슬을 받고, 프롬프트는 내 책상 앞에 서 있다. 왼쪽 아래에 결정 단추, 오른쪽에 단계별 진행과 기록](docs/images/office.webp)

![구슬을 들고 자리로 돌아가는 독의 뒷모습과, 내 책상 앞에서 승인을 기다리는 프롬프트. 책을 든 네오의 머리 위에 지식 그물이 떠 있다](docs/images/office-walking.webp)

### 큰 목표를 나눠 맡길 때

나눈 계획을 먼저 보고 승인합니다. 그다음 서로 기다릴 필요가 없는 일을 여러 냥이가 함께 하고, 사무실에서 냥이마다 무엇을 하는지 보입니다. 모의 워커로 찍은 실제 화면입니다.

![고양이 사무실: 아르콘이 지휘하고, 독은 slugify를, 큐브는 titles를 구현한다. 승인 2건이 기다린다](docs/images/office-together.webp)

| 나눈 계획을 승인 | 일마다 어디까지 왔는지 |
|---|---|
| <img src="docs/images/goal-plan-mobile.webp" width="300" alt="휴대전화 폭의 화면: 일 3개의 할 일, 바꿀 곳, 끝났다는 기준, 먼저 끝날 일과 승인 단추"> | <img src="docs/images/goal-parts-mobile.webp" width="300" alt="휴대전화 폭의 화면: 나눠 맡은 일 3개 가운데 둘은 쓰기 승인을 기다리고 하나는 앞의 일을 기다린다"> |

### 작업 화면

아래 화면은 모두 실제 MAO이며, AI 공급자 자리에 **로컬 대역 서버**를 연결하고 연습 저장소로 촬영했습니다. 화면 언어는 현재 한국어입니다.

#### 파일 쓰기 승인과 워커 인계

Claude 구독이 5시간 한도에 닿자 Codex 구독이 이어받은 모습입니다. 누가 어디까지 했는지, 내가 결정할 것이 무엇인지 한 화면에서 보입니다.

![작업 화면: 구현 에이전트가 파일 쓰기 승인을 기다리고, 실시간 기록에 Claude 구독에서 ChatGPT 구독으로 워커가 전환된 내역이 보인다](docs/images/approval-handover.webp)

#### 최종 승인: 시험, 두 검토, 변경 내용을 보고 결정

![최종 승인 화면: 코드 리뷰와 요구사항 검증 결과, diff, 시험 출력, 승인·다시 고치기·거절 버튼](docs/images/final-approval.webp)

| 첫 화면: 지금 결정할 일 | 요청과 워커 선택 |
|---|---|
| ![첫 화면: 결정할 일 2건, 순서를 기다리는 작업, 프로젝트 세 곳의 상태, 최근 끝난 작업](docs/images/home.webp) | ![프로젝트 화면: 요청 입력과 Claude 구독, ChatGPT 구독, 모의 워커 선택](docs/images/start.webp) |

| 확정 결과와 검증 상태 | 휴대전화: 한도 대기 |
|---|---|
| ![완료 화면: 커밋·브랜치·태그와 검증 항목별 상태. 대역 검토는 미검증으로 표시된다](docs/images/done.webp) | <img src="docs/images/limit-wait-mobile.webp" width="280" alt="휴대전화 화면: 구독 한도가 풀리면 스스로 이어간다는 안내와 지금 재개, 자동 재개 끄기 버튼"> |

대역으로 받은 검토는 확정 뒤에도 **미검증**으로 남고 "릴리스 준비 안 됨"으로 표시됩니다. 의도한 동작입니다.

## 어떻게 동작하나

```mermaid
flowchart LR
  A[요청] --> B[설계]
  B -- 작은 일 --> C[구현]
  B -- 큰 목표 --> P{{계획 승인}} --> W1[일 1] & W2[일 2] & W3[일 3] --> M[모으기] --> D
  C -. 파일 쓰기 .-> H1{{사람 승인}}
  C --> D[시험] --> E[정책 검사]
  E --> F[코드 리뷰]
  E --> G[요구사항 검증]
  F --> J[통합 판정]
  G --> J
  J -- 재작업 · 기본 최대 2회 --> C
  J --> H2{{최종 승인}} --> K[로컬 커밋·태그]
```

```mermaid
flowchart LR
  U[브라우저 · hnctl] -->|HTTP · WebSocket| API[FastAPI<br/>127.0.0.1]
  API --> WF[LangGraph<br/>단계와 분기]
  WF --> M[Execution Manager<br/>승인·재개·확정]
  M --> L[(실행 원장<br/>SQLite)]
  M -->|JSON Lines| S[샌드박스 러너<br/>Claude · Codex · 모의]
  M --> T[시험 샌드박스<br/>네트워크 없음]
  S -->|unix socket| R[호스트 중계<br/>목적지·모델·도구 고정<br/>한도·유료 신호 감시]
  R --> P[AI 공급자]
```

자세한 구조와 설계 결정은 [아키텍처](docs/ARCHITECTURE.md)에 있습니다.

## 빠른 시작

Ubuntu 22.04에서 `bwrap`, `systemd-run --user`, `taskset`, `git`, `python3-venv`가 필요합니다. 설치 스크립트는 sudo를 쓰지 않고 프로젝트 폴더 안에만 설치합니다.

```bash
git clone https://github.com/hacknyang-back/Multi-Agent-Orchestrator-MAO.git
cd Multi-Agent-Orchestrator-MAO
./bootstrap.sh                                              # .tools/ 와 .venv/ 생성
.venv/bin/python -m hacknyang.demo_target ~/hn-poc-target   # 연습용 저장소
.venv/bin/python -m hacknyang.api                           # 서버 (127.0.0.1:18720)
```

다른 터미널에서:

```bash
.venv/bin/hnctl web                      # 브라우저용 일회용 링크. 위쪽 '사무실'이 고양이 사무실
.venv/bin/hnctl start --target demo --task "slugify 함수를 추가하라."   # 워커를 적지 않으면 모의 워커
.venv/bin/hnctl board                    # 지금 결정할 일
```

모의 워커는 AI를 부르지 않고 정해진 시나리오로 흐름 전체를 보여 줍니다. 다루는 저장소는 `targets.toml`에 등록합니다.

### 구독 연결 (미검증)

```bash
claude setup-token                 # Claude Code가 설치되어 있어야 합니다
.venv/bin/hnctl login claude
.venv/bin/hnctl login codex        # Codex CLI가 설치되어 있어야 합니다
.venv/bin/hnctl workers            # 쓸 수 있는 워커와 한도
.venv/bin/hnctl start --target demo --task "…" --worker claude   # 또는 codex
```

> [!IMPORTANT]
> 쓰기 전에 두 계정의 **유료 추가 사용량·크레딧 자동 충전을 끄세요.** MAO는 유료 신호를 보면 멈추지만, 그 신호의 실제 형태는 아직 확인하지 못했습니다. 결제를 확실히 막는 곳은 계정 설정뿐입니다.

본인의 구독을 본인이 쓰는 **개인용 도구**입니다. 다른 사람의 로그인을 받아 서비스하는 용도가 아닙니다. 각 공급자의 최신 이용 정책을 확인하고 쓰세요.

전체 명령, 설정, 환경 변수는 [사용 안내](docs/GUIDE.md)에 있습니다.

## 안전 원칙

- **루프백 전용.** `127.0.0.1`에만 열고 HTTP와 WebSocket을 모두 인증합니다.
- **자격 증명 분리.** API 키와 ChatGPT 토큰은 호스트의 중계만 읽습니다. 예외는 하나입니다. Claude 구독 토큰은 공식 CLI가 스스로 인증하므로 샌드박스 안 CLI의 환경에 들어갑니다.
- **돈이 드는 길은 사람만 연다.** 유료 API 워커는 서버의 `HN_LIVE=1`과 요청의 `--live`가 모두 있어야 동작합니다. 자동 전환 대상이 아닙니다.
- **쓰기는 요청별 승인.** 보호 경로, 작업 폴더 밖, 심볼릭 링크 우회는 묻지 않고 거부합니다.
- **자기 평가를 믿지 않는다.** 시험은 별도 샌드박스에서 돌고, 두 검토는 서로의 결론을 보지 못하며, 확정은 사람이 합니다.
- **기본 브랜치에 병합하거나 원격에 push하지 않습니다.**

## 검증과 한계

| 시험 | 결과 (v0.5.0) |
|---|---|
| 자동 시험, SQLite | 527개 모두 통과, 실패 0, 건너뜀 0 (Ubuntu 22.04 VM) |
| 정답지 채점: 모의 워커에게 나눠 맡긴 목표 300개. 거짓말하는 워커, 맡지 않은 파일을 고치는 워커, 빈 결과, 끝없이 도는 워커, 승인 뒤에 바뀐 결과를 섞음 | 일 1,051개. 빠진 일 0, 두 번 한 일 0, 승인 없이 들어간 것 0, 거짓 완료 0. 넘길 수 있던 일 492개를 모두 넘김 |
| 깨 보기: 서버 강제 종료, 워커 죽음, 한도, 디스크 가득 참, 취소를 둘 이상 겹침 | 무작위 80번. 끝난 일을 다시 하거나 잃은 적 0 |
| 자동 시험, PostgreSQL | 나눠 맡기기와 원장 옮기기의 시험만 돌려 통과. 전체는 돌리지 않음 |
| 외부 AI 호출 · 실제 계정 로그인 | **0회** |

시험의 통과는 실기 통과가 아닙니다. 시험 방법과 미검증 목록은 [검증 문서](docs/VERIFICATION.md)에 있습니다.

**지금의 한계**
- 실제 구독 계정, 실제 모델의 작업 품질, 실제 한도·과금 신호 — 미검증
- 나눠 맡기기는 모의 워커로만 시험했습니다. 실제 모델이 일을 얼마나 잘 나누는지, 구독 한도를 얼마나 쓰는지는 모릅니다
- 역할별 워커 고정 배치, 로컬 LLM 연결, 실제 원격 Windows 빌드 — 아직 없음 또는 미검증
- 확인한 환경은 Ubuntu 22.04의 한 가지 구성과 Chromium뿐입니다

다음 계획은 [NEXT.md](NEXT.md)에 있습니다.

## 문서

| 문서 | 내용 |
|---|---|
| [사용 안내](docs/GUIDE.md) | 설치, 명령, 워커, 정책, 복구, PostgreSQL, 원격 빌드, 환경 변수 |
| [아키텍처](docs/ARCHITECTURE.md) | 구성 요소, 격리와 인증, 설계 결정 |
| [개발 기록](docs/HISTORY.md) | 최초 설계부터 안정화까지, 바뀐 것과 고친 것 |
| [검증](docs/VERIFICATION.md) | 시험 방법, 결과, 검토에서 찾은 문제, 미검증 항목 |
| [변경 이력](CHANGELOG.md) · [NEXT.md](NEXT.md) | 릴리스별 변경 · 다음 할 일과 로드맵 |

## 라이선스와 브랜드

- **[Apache License 2.0](LICENSE)입니다.** 누구나 무료로 쓰고, 고치고, 나눠 줄 수 있습니다. 나눠 줄 때는 `LICENSE`와 [NOTICE](NOTICE)를 함께 넣고, 고친 파일에는 고쳤다고 적어 주세요. HackNyang 이름과 고양이 그림은 이 라이선스에 들어 있지 않습니다([이름과 그림](BRAND.md)).
- **다른 사람의 부품은 자기 라이선스를 그대로 따릅니다**([NOTICE](NOTICE)). `hacknyang/web/sf/`의 HackNyang Shared Foundation 파일은 [Apache-2.0](hacknyang/web/sf/LICENSE)입니다([NOTICE](hacknyang/web/sf/NOTICE)). 사무실 화면의 글꼴 주아(Jua)는 [SIL OFL 1.1](hacknyang/web/office/office-jua.LICENSE.txt)이며 쓰는 글자만 담았습니다.
- **아르콘(Archon)** 은 HackNyang MAO의 공식 마스코트이며, [`MAO.png`](MAO.png)가 공식 브랜드 이미지입니다.
