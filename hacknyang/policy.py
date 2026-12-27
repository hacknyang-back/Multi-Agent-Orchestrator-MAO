"""호스트의 정책: 사람이 고치는 policy.toml을 검증해 원장에 버전으로 저장하고, 프로젝트별 유효 정책을 만든다.

정책 파일은 엔진 쪽에만 있다. 대상 저장소나 워커는 읽거나 바꿀 수 없다. 편집은 초안일 뿐이고 apply가 성공해야 쓰인다.
"""
import hashlib
import json
import re
import tomllib
from dataclasses import dataclass
from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from . import budget, judge
from .config import BadTargets
from .ledger import now
from .runners.policy import matches
from .workers import PLAN

# 코드에 고정된 제한. 정책 파일로 끄거나 예외를 둘 수 없다. (id, 내용, 집행 위치)
SYSTEM = [
    ("SYS-TOOL", "읽기 도구 3종과 파일 쓰기 도구 2종만 쓴다. 셸과 웹 도구는 없다", "러너 훅 + 호스트 재판정"),
    ("SYS-PATH", "작업 폴더 밖 경로, 링크 우회, 보이지 않는 문자가 든 경로는 거부한다", "러너 훅 + 호스트 재판정"),
    ("SYS-READONLY", "설계와 검토는 읽기 전용이다", "읽기 전용 마운트 + 호스트 재판정"),
    ("SYS-GITDIR", "Git 내부 파일은 바꿀 수 없다", "러너 훅 + 호스트 재판정"),
    ("SYS-WRITE", "규칙이 없는 파일 쓰기는 요청마다 사람이 승인한다", "호스트 승인 대기"),
    ("SYS-NET", "워커와 시험에는 네트워크가 없다. 실기 워커만 제한된 중계 소켓을 받는다", "샌드박스"),
    ("SYS-SECRET", "키와 토큰은 시험, 로그, 증거에 전달하지 않고 결과물에도 넣지 않는다. 워커에는 Claude 구독 토큰만 공식 CLI의 환경에 넣는다", "샌드박스 환경 + 기록 전 제거 + 쓰기와 결과물 검사"),
    ("SYS-PLAN", "구독 워커가 한도에 닿아도 유료 API나 추가 크레딧으로 넘어가지 않는다. 자동 전환은 구독 워커 사이에서만 한다", "정책 값 검사 + 호스트 중계"),
    ("SYS-FINAL", "시험, 검토, 정책 검사를 마친 결과물과 사람이 승인한 결과물이 같아야 확정한다", "확정 직전 대조"),
    ("SYS-GITREF", "확정은 새 브랜치 hn/<작업>과 태그 hn-<작업>만 만든다. 병합, 덮어쓰기, push는 없다. 나눠 맡은 일의 결과는 브랜치가 아닌 refs/hn-parts/<작업>에 둔다", "확정 직전 대조"),
    ("SYS-PART", "나눠 맡은 일은 사람이 승인한 계획에 적힌 곳만 바꾼다. 적힌 곳이라도 쓰기는 다른 규칙대로 승인받는다", "호스트 재판정 + 결과를 넘길 때 대조"),
]

# 이름: (형, 최소, 최대) 또는 (형, 선택지). 범위를 넘는 값은 적용되지 않는다.
SETTINGS = {
    "step_timeout_s": (float, 1, 3600), "test_timeout_s": (float, 1, 1800), "approval_ttl_s": (float, 1, 86400),
    "sandbox_mem_mb": (int, 128, 2048), "sandbox_tasks": (int, 16, 512),
    # 통합 판정(judge.py)
    "max_rework": (int, 0, 5), "rework_on": (list, ("test", "policy", "review")), "review_severity": (str, ("high", "medium", "low")),
    "on_conflict": (str, ("probe", "ask", "rework")), "final_gate": (str, ("warn", "strict")),
    # 예산(budget.py)과 증거(audit.py)
    "budget_usd": (float, 0.01, 100), "project_budget_usd": (float, 0, 10000), "call_usd": (float, 0.01, 50), "alert_at": (float, 0.1, 1),
    # 구독 한도(manager.py). 전환 대상에는 구독 워커만 적을 수 있다
    "on_limit": (str, ("switch", "wait", "ask")), "worker_order": (list, PLAN),
    # 원격 빌드(remote.py). 워크플로 자체의 제한이 15분이라 그보다 길게 잡을 수 없다
    "remote_runs_max": (int, 0, 20), "remote_timeout_min": (int, 1, 15),
    "required_evidence": (list, ("result", "test", "policy", "review", "approval", "evidence", "remote")),
}

Effect = Literal["allow", "deny", "ask", "advise"]
Text = Field(min_length=1, max_length=300)


class PolicyError(Exception):
    """정책이 없거나 해석할 수 없음. 변경을 보류한다."""


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Rule(Strict):
    id: str = Field(pattern=r"^[A-Z]{2,8}-[A-Z0-9-]{1,30}$")
    version: int = Field(ge=1)
    category: Literal["security", "design", "git"]
    kind: Literal["path", "content", "manual"]
    title: str = Text
    effect: Effect
    reason: str = Text
    next: str = Text
    verify: str = Text
    exceptable: bool = False
    repair: bool = False  # 위반을 코드 결함으로 보고 자동 재작업에 맡긴다. 아니면 멈추고 사람에게 묻는다
    paths: list[str] = []
    files: list[str] = []
    check: Literal["colors", "terms"] | None = None
    allow: list[str] = []
    terms: dict[str, str] = {}

    @model_validator(mode="after")
    def complete(self):
        if self.id.startswith(("SYS-", "PRJ-")):
            raise ValueError("SYS-, PRJ-로 시작하는 ID는 시스템이 씁니다")
        need = {"path": ["paths"], "content": ["files", "check"], "manual": ["files"]}[self.kind]
        need += {"colors": ["allow"], "terms": ["terms"], None: []}[self.check]
        if missing := [n for n in need if not getattr(self, n)]:
            raise ValueError(f"{self.kind} 규칙에 {', '.join(missing)}이(가) 필요합니다")
        if self.repair and self.kind != "content":
            raise ValueError("repair는 content 규칙에만 씁니다")
        if self.kind == "manual" and self.effect not in ("ask", "advise"):
            raise ValueError("manual 규칙의 effect는 ask 또는 advise입니다")
        return self


class Exception_(Strict):
    """사유·승인 주체·만료가 모두 있어야 한다."""
    rule: str | None = None
    setting: str | None = None
    effect: Effect | None = None
    add: list[str] = []
    value: int | float | str | list[str] | None = None
    reason: str = Text
    approved_by: str = Text
    expires: date


class Decision(Strict):
    adopted: bool
    decided_by: str = Text
    on: date


class Project(Strict):
    runtime: Decision | None = None
    design_system: Decision | None = None
    exception: list[Exception_] = []


class Document(Strict):
    schema_: Literal[1] = Field(alias="schema")
    version: str = Field(min_length=1, max_length=40)
    settings: dict[str, int | float | str | list[str]] = {}
    rule: list[Rule] = []
    project: dict[str, Project] = {}

    @model_validator(mode="after")
    def consistent(self):
        rules = {r.id: r for r in self.rule}
        if len(rules) != len(self.rule):
            raise ValueError("규칙 ID가 겹칩니다")
        for name, value in self.settings.items():
            check_setting(name, value)
        for name, p in self.project.items():
            for e in p.exception:
                where = f"{name}의 예외 {e.rule or e.setting}"
                if (e.rule is None) == (e.setting is None):
                    raise ValueError(f"{name}의 예외에는 rule과 setting 중 하나만 적습니다")
                if e.setting:
                    if e.value is None or e.effect or e.add:
                        raise ValueError(f"{where}: value만 적습니다")
                    check_setting(e.setting, e.value)
                elif e.rule.startswith(("SYS-", "PRJ-")):
                    raise ValueError(f"{where}: 시스템 필수 제한에는 예외를 둘 수 없습니다")
                elif e.rule not in rules:
                    raise ValueError(f"{where}: 없는 규칙입니다")
                elif not rules[e.rule].exceptable:
                    raise ValueError(f"{where}: 예외를 허용하지 않는 규칙입니다")
                elif bool(e.effect) == bool(e.add) or e.value is not None:
                    raise ValueError(f"{where}: effect와 add 중 하나만 적습니다")
                elif e.add and rules[e.rule].check != "colors":
                    raise ValueError(f"{where}: add는 색 규칙에만 씁니다")
        return self


def check_setting(name, value):
    if name not in SETTINGS:
        raise ValueError(f"모르는 설정입니다: {name}")
    kind, *limit = SETTINGS[name]
    if kind in (int, float):
        if isinstance(value, bool) or not isinstance(value, (int, float) if kind is float else int) or not limit[0] <= value <= limit[1]:
            raise ValueError(f"설정 {name}은(는) {limit[0]}~{limit[1]} 범위의 {'수' if kind is float else '정수'}입니다")
    elif kind is list:
        if not isinstance(value, list) or len(set(value)) != len(value) or set(value) - set(limit[0]):
            raise ValueError(f"설정 {name}은(는) {', '.join(limit[0])} 중에서 고른 목록입니다")
    elif value not in limit[0]:
        raise ValueError(f"설정 {name}은(는) {', '.join(limit[0])} 중 하나입니다")


def parse(text: str) -> Document:
    try:
        return Document.model_validate(tomllib.loads(text))
    except tomllib.TOMLDecodeError as e:
        raise PolicyError(f"정책 파일의 문법이 잘못되었습니다: {e}") from None
    except ValidationError as e:
        lines = [f"{'.'.join(map(str, x['loc'])) or '전체'}: {x['msg'].removeprefix('Value error, ')}" for x in e.errors()[:5]]
        raise PolicyError("정책 파일이 올바르지 않습니다: " + "; ".join(lines)) from None


@dataclass(frozen=True)
class Effective:
    """한 프로젝트에 지금 적용되는 정책. hash는 version 표기가 아니라 내용에만 묶인다."""
    version: str
    hash: str
    body: dict

    @property
    def path_rules(self):
        return [r for r in self.body["rules"] if r["kind"] == "path"]

    def setting(self, name, default=None):
        return self.body["settings"].get(name, default)

    @property
    def judging(self) -> dict:
        return {k: self.setting(k, v) for k, v in judge.DEFAULTS.items()}

    @property
    def budget(self) -> dict:
        return {k: self.setting(k, v) for k, v in budget.DEFAULTS.items()}


def resolve(doc: Document, name: str, target: dict, today: date) -> Effective:
    project = doc.project.get(name, Project())
    live = [e for e in project.exception if e.expires >= today]  # 만료일 당일까지 유효
    rules = [{"id": "PRJ-PROTECTED", "version": 1, "category": "security", "kind": "path", "title": "프로젝트 보호 경로",
              "paths": ["/" + p.lstrip("/") for p in target["protected"]], "effect": "deny", "layer": "프로젝트",
              "reason": "이 프로젝트가 보호하는 경로입니다", "next": "이 파일을 바꾸지 않는 방법으로 다시 요청하세요",
              "verify": "쓰기 요청과 확정 직전 변경 목록을 대조"}]
    for r in doc.rule:
        if r.category == "design" and not (project.design_system and project.design_system.adopted):
            continue
        d = {**r.model_dump(exclude_defaults=True), "layer": "공통"}
        for e in live:
            if e.rule == r.id:
                d.update(effect=e.effect or d["effect"], layer="프로젝트 예외",
                         exception={"reason": e.reason, "approved_by": e.approved_by, "expires": e.expires.isoformat()})
                if e.add:
                    d["allow"] = d["allow"] + e.add
        rules.append(d)
    body = {"project": name, "repo": str(target["repo"]), "test_cmd": target["test_cmd"],
            "settings": {**doc.settings, **{e.setting: e.value for e in live if e.setting}},
            "adoption": {k: v.model_dump(mode="json") if (v := getattr(project, k)) else None for k in ("runtime", "design_system")},
            "rules": rules}
    digest = hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    return Effective(doc.version, digest, body)


COLOR = re.compile(r"#[0-9a-fA-F]{3,8}\b|\b(?:rgb|hsl|hwb|lab|lch|oklab|oklch|color)a?\((?:[^()\n]{0,200}\))?")  # 인자를 읽지 못하면 이름만 잡혀 위반이 된다


def _color(c: str) -> str:
    c = c.lower()
    return "#" + "".join(x * 2 for x in c[1:]) if re.fullmatch(r"#[0-9a-f]{3,4}", c) else c


def check_lines(rules, path: str, lines) -> list[dict]:
    """바뀐 줄 [(번호, 내용)]에 대한 자동 검사. 원문 대신 걸린 표현만 돌려준다."""
    out, lines = [], list(lines)  # 규칙마다 다시 훑는다
    for r in rules:
        if r["kind"] != "content" or r["effect"] == "allow" or not matches(path, r["files"]):
            continue
        ok = {_color(c) for c in r.get("allow", [])}
        for n, text in lines:
            found = [(c, "") for c in COLOR.findall(text) if _color(c) not in ok] if r["check"] == "colors" else \
                [(bad, good) for bad, good in r["terms"].items() if bad in text]
            out += [{"rule": r["id"], "version": r["version"], "effect": r["effect"], "path": path, "line": n,
                     "found": bad[:60], "use": good, "repair": r.get("repair", False), "reason": r["reason"], "next": r["next"]} for bad, good in found]
    return out


def manual_checks(rules, paths) -> list[dict]:
    """자동으로 판단하지 않고 사람이 화면을 보고 정할 항목."""
    return [{"rule": r["id"], "version": r["version"], "title": r["title"], "reason": r["reason"], "next": r["next"], "paths": hit}
            for r in rules if r["kind"] == "manual" and (hit := [p for p in paths if matches(p, r["files"])])]


def changes(old: Document | None, new: Document) -> list[dict]:
    """두 정책의 차이를 항목별로."""
    def flat(d):
        if d is None:
            return {}
        out = {f"설정 {k}": v for k, v in d.settings.items()}
        out |= {f"규칙 {r.id}": r.model_dump(mode="json", exclude_defaults=True) for r in d.rule}
        for name, p in d.project.items():
            for k in ("runtime", "design_system"):
                out[f"{name} {k} 채택"] = (v := getattr(p, k)) and v.model_dump(mode="json")
            for i, e in enumerate(p.exception):
                out[f"{name} 예외 {e.rule or e.setting} #{i + 1}"] = e.model_dump(mode="json", exclude_defaults=True)
        return out
    a, b = flat(old), flat(new)
    return [{"what": k, "from": a.get(k), "to": b.get(k)} for k in [*a, *(k for k in b if k not in a)] if a.get(k) != b.get(k)]


class PolicyStore:
    """활성 정책은 원장의 마지막 행이다. 적용도 복귀도 새 행을 더할 뿐 이전 행을 고치지 않는다."""

    def __init__(self, cfg, led):
        self.cfg, self.led = cfg, led
        self._parsed = (None, None)

    def active(self):
        row = self.led.one("SELECT * FROM policies ORDER BY n DESC LIMIT 1")
        if row is None:
            raise PolicyError("적용된 정책이 없습니다. policy.toml을 확인하고 hnctl policy apply를 실행하세요")
        return row

    def document(self) -> Document:
        row = self.active()
        if self._parsed[0] != row["n"]:
            self._parsed = (row["n"], parse(row["body"]))
        return self._parsed[1]

    def effective(self, target_name: str) -> Effective:
        doc = self.document()
        return resolve(doc, target_name, self.cfg.target(target_name), date.today())

    def draft(self) -> tuple[str, Document]:
        path = self.cfg.policy_file.resolve()
        try:
            targets = self.cfg.targets()
        except BadTargets as e:
            raise PolicyError(str(e)) from None
        for name, t in targets.items():  # 덜 적은 칸이 다른 프로젝트를 막지 않게, 저장소 경로가 있으면 그것만 본다
            if isinstance(t, dict) and isinstance(t.get("repo"), str) and path.is_relative_to(self.cfg.repo_path(t["repo"])):
                raise PolicyError(f"정책 파일이 대상 저장소 {name} 안에 있습니다. 워커가 바꿀 수 없는 곳에 두세요")
        try:
            text = path.read_text()
        except (OSError, UnicodeDecodeError) as e:
            raise PolicyError(f"정책 파일을 읽을 수 없습니다: {e}") from None
        doc = parse(text)
        same = self.led.one("SELECT n FROM policies WHERE version=? AND body<>? LIMIT 1", doc.version, text)
        if same:
            raise PolicyError(f"버전 {doc.version}은(는) 다른 내용으로 이미 쓰였습니다(기록 {same['n']}). version을 올리세요")
        return text, doc

    def _activate(self, body, version, action, db):
        n = db.execute("SELECT COALESCE(MAX(n),0)+1 FROM policies").fetchone()[0]
        db.execute("INSERT INTO policies(n,version,sha256,body,action,created_at) VALUES(?,?,?,?,?,?)",
                   (n, version, hashlib.sha256(body.encode()).hexdigest(), body, action, now()))
        return n

    def apply(self, action="apply") -> int:
        text, doc = self.draft()
        last = self.led.one("SELECT n, body FROM policies ORDER BY n DESC LIMIT 1")
        if last and last["body"] == text:
            return last["n"]
        with self.led.tx() as db:
            return self._activate(text, doc.version, action, db)

    def rollback(self, n: int) -> int:
        row = self.led.one("SELECT * FROM policies WHERE n=?", n)
        if row is None:
            raise KeyError(n)
        parse(row["body"])  # 이 엔진이 더는 해석하지 못하는 버전으로는 돌아가지 않는다
        with self.led.tx() as db:
            return self._activate(row["body"], row["version"], f"rollback:{n}", db)

    def bootstrap(self) -> str | None:
        """첫 실행에만 policy.toml을 적용한다. 실패하면 사유를 돌려주고 작업 시작을 막는다."""
        try:
            if self.led.one("SELECT 1 FROM policies") is None:
                self.apply("initial")
            self.document()
        except PolicyError as e:
            return str(e)

    def overview(self) -> dict:
        cols = "n, version, sha256, action, created_at"
        out = {"history": [dict(r) for r in self.led.all(f"SELECT {cols} FROM policies ORDER BY n DESC LIMIT 20")],
               "system": [{"id": i, "title": t, "where": w} for i, t, w in SYSTEM], "error": None, "draft": {"error": None, "changes": []}}
        current = None
        try:
            current = self.document()
        except PolicyError as e:
            out["error"] = str(e)
        try:
            out["draft"]["changes"] = changes(current, self.draft()[1])
        except PolicyError as e:
            out["draft"]["error"] = str(e)
        return out

    def expired(self, target_name) -> list[dict]:
        p = self.document().project.get(target_name, Project())
        return [e.model_dump(mode="json", exclude_defaults=True) for e in p.exception if e.expires < date.today()]
