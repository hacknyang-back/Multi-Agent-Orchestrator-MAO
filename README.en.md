# HackNyang MAO · Archon

**Split a goal into tasks and review the combined result.**

[Get source v0.5.0](https://github.com/hacknyang-back/Multi-Agent-Orchestrator-MAO/releases/tag/v0.5.0)　·　Ubuntu 22.04　·　[한국어](README.md)

**Quick start**　Check out the tag, verify prerequisites and run bootstrap.sh as a regular user.

Assign the same tasks to mock workers in sequence and in parallel. Compare wait times and review the merged result.

<p align="center"><img src="docs/images/office.webp" width="620" alt="HackNyang MAO · Archon — Split a goal into tasks and review the combined result."></p>

<details>
<summary><strong>Files and SHA-256</strong></summary>

#### [v0.5.0](https://github.com/hacknyang-back/Multi-Agent-Orchestrator-MAO/releases/tag/v0.5.0) · 2026-12-27 UTC

[Tagged source](https://github.com/hacknyang-back/Multi-Agent-Orchestrator-MAO/tree/2c4862e682a8ddfa3af5266c4c690411032bb66d) · No separate installer or published file SHA-256

</details>

<details>
<summary><strong>Test results, limitations and development history</strong></summary>

Four mock tasks took 84 s in sequence and 51 s in pairs. Real subscription limits and model latency remain unverified.

[Setup & usage](https://github.com/hacknyang-back/Multi-Agent-Orchestrator-MAO/blob/2c4862e682a8ddfa3af5266c4c690411032bb66d/README.md) · [Tests](https://github.com/hacknyang-back/Multi-Agent-Orchestrator-MAO/blob/2c4862e682a8ddfa3af5266c4c690411032bb66d/docs/VERIFICATION.md) · [History](https://github.com/hacknyang-back/Multi-Agent-Orchestrator-MAO/blob/2c4862e682a8ddfa3af5266c4c690411032bb66d/CHANGELOG.md) · [Roadmap & gaps](https://github.com/hacknyang-back/Multi-Agent-Orchestrator-MAO/blob/2c4862e682a8ddfa3af5266c4c690411032bb66d/NEXT.md)

</details>

---

> **Full guide and project history**

<div align="center">
  <img src="docs/images/hero.webp" width="820" alt="Archon, the official HackNyang MAO mascot: a tuxedo cat with a gold crown and a conductor's baton on a red podium">
  <h1>HackNyang MAO</h1>
  <p><strong>Multi-Agent Orchestrator · Archon</strong></p>
  <p>AI agents design, implement and review. <b>A person decides what actually changes.</b></p>
  <p><a href="README.md">한국어</a> · English</p>
  <p>
    <img src="https://img.shields.io/badge/version-0.5.0-d4af37" alt="version 0.5.0">
    <img src="https://img.shields.io/badge/Ubuntu-22.04_LTS-E95420?logo=ubuntu&logoColor=white" alt="Ubuntu 22.04 LTS">
    <img src="https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white" alt="Python 3.12">
    <img src="https://img.shields.io/badge/bind-127.0.0.1-555" alt="loopback only">
    <img src="https://img.shields.io/badge/real_accounts-unverified-b45309" alt="real accounts unverified">
  </p>
  <p><a href="#screens">Screens</a> · <a href="#how-it-works">How it works</a> · <a href="#quick-start">Quick start</a> · <a href="#safety">Safety</a> · <a href="#verification-and-limits">Verification</a> · <a href="#documents">Documents</a></p>
</div>

> [!WARNING]
> **This is an early (0.x) version. Integration with real Claude and ChatGPT subscription accounts has NOT been verified.**
> The subscription workers have only been tested by running the installed official CLIs against **local stub servers**. No real sign-in, real model response, or real limit or billing signal has ever been observed.
> The mock worker lets you try the whole flow without any account.

## What it does

Ask for one feature in a small repository and MAO takes it along a single path: **design → implement → independent tests → policy check → two independent reviews → verdict → final human approval → local commit and tag.**
**Archon splits a big goal into small items**, gives independent items to several agents at the same time, merges the results, tests the merged result again and asks you once.
The browser and the terminal client (`hnctl`) work on the same tasks.

| | |
|---|---|
| **A person decides** | Every file write is approved or denied; the reason for a denial goes back to the agent. Only a person finalizes a result. |
| **Split and run together** | You approve the plan and the merged result. Every item has its own work folder and cannot write outside its own paths. If anything is missing, MAO says what is left instead of "done". |
| **Subscriptions first** | Uses the official tools of your Claude and ChatGPT subscriptions. It **never switches to a paid API or extra credits by itself.** |
| **Usage limits** | When a subscription hits its limit, the other subscription worker takes over, or MAO waits for the reset and resumes on its own. |
| **Isolation** | Workers and tests run in separate sandboxes with no network. If isolation is unavailable, nothing runs. |
| **Recovery** | Pause and resume, or restart after a crash; the ledger drives the same task forward. Commit and tag are created exactly once. |
| **Evidence** | Records which tree was accepted on which tests, reviews and approvals, with hashes. |

## Screens

### The cat office

The HackNyang cats show what is happening right now, in the same office as on the [HackNyang home page](https://hacknyang-back.github.io). Archon conducts, the cat in charge gets up and fetches a knowledge orb from Neo, and a cat that wants to write a file walks to your desk and waits for your answer. A failed test makes the cat sweat; a usage limit puts it to sleep and Rescue takes over.
**Every movement comes from the run ledger.** Nothing is shown that was not recorded, you approve or deny on the spot, and finished tasks can be replayed from the start. When no task is open, the cats sometimes stroll to the bookshelf: no orb, no speech bubble, and the cat list says it is only a stroll.

![Cat office: a cartoon office with eight rooms and twenty cats. Dock receives an orb from Neo, who wears a star hat, and Prompt waits at your desk. A decision button at the lower left, the step list and log on the right](docs/images/office.webp)

![Dock, seen from behind, carries an orb back to its seat while Prompt waits for approval at your desk. A web of knowledge glows above Neo and the book](docs/images/office-walking.webp)

### Splitting a big goal

You approve the plan first. Independent items then run at the same time, and the office shows what each cat is doing. Real screens, taken with the mock worker.

![Cat office: Archon conducts while Dock implements slugify and Cube implements titles; two approvals are waiting](docs/images/office-together.webp)

| Approving the plan | Where each item stands |
|---|---|
| <img src="docs/images/goal-plan-mobile.webp" width="300" alt="Phone-width screen listing three items with their paths, done criteria and dependencies, and an approve button"> | <img src="docs/images/goal-parts-mobile.webp" width="300" alt="Phone-width screen: two of three items wait for write approval and one waits for the others"> |

### Task screens

All screenshots show the real MAO with **local stub servers** in place of the AI providers, working on a practice repository. The user interface is currently Korean only.

#### Write approval and worker handover

The Claude subscription hit its 5-hour limit and the Codex subscription took over.

![Task screen: the implementing agent waits for a file-write approval; the live log shows the handover from the Claude subscription to the ChatGPT subscription](docs/images/approval-handover.webp)

#### Final approval: decide from tests, two reviews and the diff

![Final approval screen with code review, requirement check, diff, test output and approve / redo / reject buttons](docs/images/final-approval.webp)

| Home: what needs a decision | New request and worker choice |
|---|---|
| ![Home screen with two pending decisions, a queued task, the status of three projects and recently finished tasks](docs/images/home.webp) | ![Project screen with a request box and a choice of Claude subscription, ChatGPT subscription or mock worker](docs/images/start.webp) |

| Result and verification status | Phone: waiting for a limit reset |
|---|---|
| ![Done screen with commit, branch, tag and per-item verification status; stub reviews are marked unverified](docs/images/done.webp) | <img src="docs/images/limit-wait-mobile.webp" width="280" alt="Phone screen saying the task resumes by itself when the limit resets, with resume-now and turn-off-auto-resume buttons"> |

Reviews produced by a stand-in stay **unverified** even after the result is finalized. That is intentional.

## How it works

```mermaid
flowchart LR
  A[Request] --> B[Design]
  B -- small task --> C[Implement]
  B -- big goal --> P{{Plan approval}} --> W1[Item 1] & W2[Item 2] & W3[Item 3] --> M[Merge] --> D
  C -. file write .-> H1{{Human approval}}
  C --> D[Tests] --> E[Policy check]
  E --> F[Code review]
  E --> G[Requirement check]
  F --> J[Verdict]
  G --> J
  J -- rework · 2 rounds by default --> C
  J --> H2{{Final approval}} --> K[Local commit and tag]
```

```mermaid
flowchart LR
  U[Browser · hnctl] -->|HTTP · WebSocket| API[FastAPI<br/>127.0.0.1]
  API --> WF[LangGraph<br/>steps and branches]
  WF --> M[Execution Manager<br/>approval, resume, finalize]
  M --> L[(Ledger<br/>SQLite)]
  M -->|JSON Lines| S[Sandboxed runner<br/>Claude · Codex · mock]
  M --> T[Test sandbox<br/>no network]
  S -->|unix socket| R[Host relay<br/>fixed destination, model, tools<br/>watches limit and paid signals]
  R --> P[AI provider]
```

## Quick start

Ubuntu 22.04 with `bwrap`, `systemd-run --user`, `taskset`, `git` and `python3-venv`. The setup script uses no sudo and installs only inside the project folder.

```bash
git clone https://github.com/hacknyang-back/Multi-Agent-Orchestrator-MAO.git
cd Multi-Agent-Orchestrator-MAO
./bootstrap.sh                                              # creates .tools/ and .venv/
.venv/bin/python -m hacknyang.demo_target ~/hn-poc-target   # practice repository
.venv/bin/python -m hacknyang.api                           # server on 127.0.0.1:18720
```

In another terminal:

```bash
.venv/bin/hnctl web                      # one-time browser link; the cat office is '사무실' in the header
.venv/bin/hnctl start --target demo --task "Add a slugify function."   # mock worker unless you name one
.venv/bin/hnctl board                    # what needs your decision
```

The mock worker calls no AI and walks through the whole flow with a scripted scenario. Repositories MAO may work on are listed in `targets.toml`.

### Connecting subscriptions (unverified)

```bash
claude setup-token                 # requires Claude Code
.venv/bin/hnctl login claude
.venv/bin/hnctl login codex        # requires the Codex CLI
.venv/bin/hnctl workers
.venv/bin/hnctl start --target demo --task "…" --worker claude   # or codex
```

> [!IMPORTANT]
> **Turn off paid extra usage and automatic credit top-up on both accounts first.** MAO stops when it sees a paid signal, but the real form of those signals has not been confirmed. Only your account settings can reliably prevent a charge.

This is a **personal tool** for using your own subscriptions, not for serving other people's logins. Check each provider's current usage policy.

## Safety

- **Loopback only**, with authentication on both HTTP and WebSocket.
- **Credentials stay on the host.** API keys and ChatGPT tokens are read only by the host relay. One exception: the Claude subscription token is placed in the environment of the official CLI inside the sandbox, because that CLI authenticates itself.
- **Only a person opens a paid path.** The paid API worker needs both `HN_LIVE=1` on the server and `--live` on the request, and is never an automatic fallback.
- **Writes are approved one by one.** Protected paths, paths outside the work folder and symlink tricks are refused without asking.
- **No self-grading.** Tests run in a separate sandbox, the two reviewers cannot see each other, and a person finalizes.
- **Never merges into your default branch and never pushes.**

## Verification and limits

| Suite | Result (v0.5.0) |
|---|---|
| Automated tests, SQLite | 527 passed, 0 failed, 0 skipped (Ubuntu 22.04 VM) |
| Answer-sheet grading: 300 goals split among mock workers, including workers that lie, edit files they were not given, return nothing or never stop, and results changed after approval | 1,051 items. 0 missing, 0 done twice, 0 unapproved, 0 falsely reported as done. All 492 items that could be delivered were delivered |
| Overlapping faults: server kill, worker death, usage limit, full disk, cancel | 80 random runs. No finished item was lost or done twice |
| Automated tests, PostgreSQL | Only the split-goal and migration tests were run, and passed. The full suite was not run |
| External AI calls · real account sign-ins | **0** |

Passing these tests is not a live-account pass. See [verification](docs/VERIFICATION.md) (Korean).

**Current limits**
- Real subscription accounts, real model quality and real limit or billing signals are unverified
- Splitting has only been tested with mock workers. How well real models split work, and how much of a subscription limit that uses, is unknown
- No per-role worker assignment or local LLM yet; real remote Windows builds are unverified
- Checked on one Ubuntu 22.04 setup and on Chromium only

## Documents

The detailed documents are in Korean: [guide](docs/GUIDE.md) · [architecture](docs/ARCHITECTURE.md) · [development history](docs/HISTORY.md) · [verification](docs/VERIFICATION.md) · [changelog](CHANGELOG.md) · [next steps](NEXT.md)

## License and brand

- **[Apache License 2.0](LICENSE).** Free to use, change and share. When you share it, include `LICENSE` and [NOTICE](NOTICE) and say which files you changed. The HackNyang name and the cat artwork are not part of this license ([BRAND.md](BRAND.md), Korean).
- **Third-party parts keep their own licenses** ([NOTICE](NOTICE)). The HackNyang Shared Foundation files under `hacknyang/web/sf/` are [Apache-2.0](hacknyang/web/sf/LICENSE) ([NOTICE](hacknyang/web/sf/NOTICE)). The office screen uses a subset of the Jua font under the [SIL OFL 1.1](hacknyang/web/office/office-jua.LICENSE.txt).
- **Archon** is the official mascot of HackNyang MAO; [`MAO.png`](MAO.png) is the official brand image.
