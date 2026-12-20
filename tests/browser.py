"""이미 설치된 Chromium을 DevTools 프로토콜로 조종하는 최소 드라이버(추가 의존성 없음).

HN_CHROMIUM으로 실행 파일을 지정할 수 있다. 없으면 사용자 캐시의 Playwright용 Chromium을 읽기만 해서 쓴다.
"""
import base64
import itertools
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from websockets.sync.client import connect


def find():
    cached = sorted(Path.home().glob(".cache/ms-playwright/chromium*/chrome-*linux*/chrome*"))
    cached = [str(p) for p in cached if p.name in ("chrome", "chrome-headless-shell") and os.access(p, os.X_OK)]
    return os.environ.get("HN_CHROMIUM") or shutil.which("chromium") or (cached[-1] if cached else None)


class Browser:
    def __init__(self):
        self.dir = tempfile.mkdtemp(prefix="hn-chromium-")  # 사용자 프로필과 분리
        self.proc = subprocess.Popen(
            [find(), "--headless=new", "--remote-debugging-port=0", f"--user-data-dir={self.dir}", "--no-first-run",
             "--disable-background-networking", "--disable-gpu", "about:blank"], stderr=subprocess.PIPE, text=True)
        for line in self.proc.stderr:
            if m := re.search(r"ws://\S+", line):
                break
        else:
            raise RuntimeError("Chromium이 시작되지 않았습니다")
        self.conn = connect(m.group(), max_size=None)
        self.ws = self.conn.__enter__()
        self.ids, self.log = itertools.count(1), []

    def send(self, method, session=None, **params):
        n = next(self.ids)
        self.ws.send(json.dumps({"id": n, "method": method, "params": params, **({"sessionId": session} if session else {})}))
        while True:
            msg = json.loads(self.ws.recv(timeout=30))
            if msg.get("id") == n:
                assert "error" not in msg, (method, msg["error"])
                return msg["result"]
            self.log.append(msg)

    def page(self, url="about:blank", width=1280, height=900):
        return Page(self, url, width, height)

    def close(self):
        self.conn.__exit__(None, None, None)
        self.proc.terminate()
        self.proc.wait(10)
        shutil.rmtree(self.dir, ignore_errors=True)


class Page:
    def __init__(self, browser, url, width, height):
        self.b = browser
        self.target = browser.send("Target.createTarget", url="about:blank")["targetId"]
        self.s = browser.send("Target.attachToTarget", targetId=self.target, flatten=True)["sessionId"]
        for domain in ("Page", "Runtime", "Network", "Log"):
            self.cmd(f"{domain}.enable")
        self.size(width, height)
        if url != "about:blank":
            self.goto(url)

    def cmd(self, method, **params):
        return self.b.send(method, self.s, **params)

    def size(self, width, height):
        self.cmd("Emulation.setDeviceMetricsOverride", width=width, height=height, deviceScaleFactor=1, mobile=width < 600)

    def goto(self, url):
        self.cmd("Page.navigate", url=url)

    def js(self, expr):
        r = self.cmd("Runtime.evaluate", expression=expr, awaitPromise=True, returnByValue=True, userGesture=True)
        assert "exceptionDetails" not in r, r["exceptionDetails"]
        return r["result"].get("value")

    def until(self, expr, timeout=30):
        """JS 식이 참이 될 때까지 기다려 그 값을 돌려준다."""
        end = time.time() + timeout
        while True:
            try:
                value = self.js(expr)
            except AssertionError:
                value = None  # 이동 중
            if value:
                return value
            assert time.time() < end, f"화면 대기 시간 초과: {expr}\n{self.text()[:1500]}"
            time.sleep(0.05)

    def text(self):
        return self.js("document.body.innerText")

    def see(self, text, timeout=30):
        return self.until(f"document.body.innerText.includes({json.dumps(text)})", timeout)

    def button(self, name):
        return f"[...document.querySelectorAll('button')].find(b => b.textContent === {json.dumps(name)} && !b.disabled)"

    def click(self, name):
        """실제 마우스 입력으로 누른다: 가려졌거나 화면 밖이면 실패한다."""
        self.until(f"!!({self.button(name)})")
        x, y, hit = self.js(f"(() => {{ const b = {self.button(name)}; b.scrollIntoView({{block: 'nearest'}}); "
                            "const r = b.getBoundingClientRect(), x = r.x + r.width / 2, y = r.y + r.height / 2; "
                            "return [x, y, document.elementFromPoint(x, y) === b]; })()")
        assert hit, f"'{name}' 버튼이 가려져 있습니다"
        for kind in ("mousePressed", "mouseReleased"):
            self.cmd("Input.dispatchMouseEvent", type=kind, x=x, y=y, button="left", clickCount=1)

    def type(self, selector, text):
        self.until(f"!!document.querySelector({json.dumps(selector)})")
        self.js(f"document.querySelector({json.dumps(selector)}).focus()")
        self.cmd("Input.insertText", text=text)

    def shot(self, path):
        data = self.cmd("Page.captureScreenshot", format="png", captureBeyondViewport=True)["data"]
        Path(path).write_bytes(base64.b64decode(data))

    def problems(self):
        """이 브라우저에서 난 스크립트 예외와 CSP 위반."""
        self.js("1")
        return [m["params"] for m in self.b.log if m.get("method") == "Runtime.exceptionThrown"
                or m.get("method") == "Log.entryAdded" and m["params"]["entry"]["source"] == "security"]
