"""Offline test for the browser profile folders and browser reuse (no browser, no network). Windows only.

Run from backend/: python devtools/test_browser_profile.py
"""
import ctypes
import logging
import sys
import tempfile
from ctypes import wintypes
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from patchright import sync_api

import browser_search
import search as search_mod
from topic_gap import browser_rivals

logging.basicConfig(level=logging.INFO, format="%(message)s")
logger = logging.getLogger("test_browser_profile")


class Pw:
    def __init__(self, fail=lambda folder, channel: None):
        self.chromium, self.fail, self.calls = self, fail, []

    def launch_persistent_context(self, folder, channel, args, **kw):
        self.calls.append((Path(folder).name, channel, args))
        msg = self.fail(Path(folder).name, channel)
        if msg:
            raise RuntimeError(msg)
        return "ctx"

    def tried(self):
        return [c[:2] for c in self.calls]


def launch(base, fail=lambda folder, channel: None, reset=True):
    if reset:
        browser_rivals._working_channel = None
    pw = Pw(fail)
    assert browser_rivals._launch(pw, profile=base) == "ctx"
    return pw


def lock(path):
    create = ctypes.windll.kernel32.CreateFileW
    create.restype = ctypes.c_void_p
    create.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                       wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p]
    handle = create(str(path), 0x80000000, 0, None, 3, 0x80, None)   # read, share mode 0, open existing
    assert handle not in (None, ctypes.c_void_p(-1).value)
    return handle


def unlock(handle):
    ctypes.windll.kernel32.CloseHandle(ctypes.c_void_p(handle))


with tempfile.TemporaryDirectory() as tmp:
    base = Path(tmp) / "prof"

    pw = launch(base)
    assert pw.tried() == [("prof", "msedge")]
    assert "--noerrdialogs" in pw.calls[0][2]

    edge_down = lambda folder, channel: "Executable doesn't exist\nmore" if channel == "msedge" else None
    assert launch(base, edge_down).tried() == [("prof", "msedge"), ("prof_chrome", "chrome")]
    assert launch(base, reset=False).tried() == [("prof_chrome", "chrome")]

    in_use = lambda folder, channel: "closed\nOpening in existing browser session." if folder == "prof" else None
    assert launch(base, in_use).tried() == [("prof", "msedge"), ("prof_2", "msedge")]

    for name in ("prof", "prof_2", "prof_3"):
        (Path(tmp) / name / "Default").mkdir(parents=True)
        (Path(tmp) / name / "Default" / "Preferences").write_text("{}")
    handles = [lock(base / "Default" / "Preferences")]
    try:
        assert not browser_rivals._readable(base)
        assert launch(base).tried() == [("prof_2", "msedge")]
    finally:
        unlock(handles.pop())
    assert browser_rivals._readable(base)
    assert launch(base).tried() == [("prof", "msedge")]

    try:
        for name in ("prof", "prof_2", "prof_3"):
            handles.append(lock(Path(tmp) / name / "Default" / "Preferences"))
        assert launch(base).tried() == [("prof", "msedge")]
    finally:
        for h in handles:
            unlock(h)

    browser_rivals._working_channel = None
    pw = Pw(lambda folder, channel: f"no {channel}")
    try:
        browser_rivals._launch(pw, profile=base)
    except RuntimeError as e:
        assert str(e) == "no chrome"
    else:
        raise AssertionError("no error raised")
    assert [c[1] for c in pw.calls] == ["msedge", "chrome"]
    assert browser_rivals._working_channel is None


class Ctx:
    def __init__(self):
        self.pages, self.closed = [object()], False

    def close(self):
        self.closed = True


class FakePlaywright:
    def start(self):
        return self

    def stop(self):
        pass


launched, outcomes = [], []


def fake_launch(pw, profile=None):
    launched.append(Ctx())
    return launched[-1]


def fake_run_query(page, query):
    out = outcomes.pop(0)
    if isinstance(out, Exception):
        raise out
    return out


def reset(*results):
    launched.clear()
    outcomes[:] = results
    browser_search._jobs = browser_search.queue.Queue()
    browser_search._worker = None
    browser_search._paused_until = 0.0


def ask(query):
    return browser_search._submit(query).exception(timeout=10)


real = (browser_rivals._launch, browser_search._run_query, sync_api.sync_playwright, browser_search._GAP_S,
        browser_search._IDLE_CLOSE_S, browser_search.random.uniform, search_mod.cache_lookup)
try:
    browser_rivals._launch, browser_search._run_query = fake_launch, fake_run_query
    sync_api.sync_playwright = FakePlaywright
    browser_search._GAP_S, browser_search._IDLE_CLOSE_S = 0, 0.5
    browser_search.random.uniform = lambda a, b: 0
    search_mod.cache_lookup = lambda *a: None

    reset(*[RuntimeError("Page.goto: net::ERR_INTERNET_DISCONNECTED at x\nCall log") for _ in range(3)])
    for i in range(3):
        assert ask(f"q{i}") is not None
        assert len(launched) == 1 and not launched[0].closed
    browser_search._worker.join(10)

    reset(sync_api.TimeoutError("Timeout 45000ms exceeded."), [])
    assert ask("a") is not None and ask("b") is None
    assert len(launched) == 1
    browser_search._worker.join(10)

    reset(RuntimeError("Target page, context or browser has been closed"), [])
    assert ask("a") is not None and ask("b") is None
    assert len(launched) == 2 and launched[0].closed
    browser_search._worker.join(10)

    reset(RuntimeError())
    assert browser_search.search("empty message", logger) is None
    browser_search._worker.join(10)
finally:
    (browser_rivals._launch, browser_search._run_query, sync_api.sync_playwright, browser_search._GAP_S,
     browser_search._IDLE_CLOSE_S, browser_search.random.uniform, search_mod.cache_lookup) = real
print("OK")
