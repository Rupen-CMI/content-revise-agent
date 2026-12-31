"""FastAPI backend for the CMI Blog Revamp Agent.

Serves the JSON API consumed by ``../frontend`` (also served statically from
``/`` when the frontend directory is present):

    POST /upload            multipart .docx  -> { filename, article }
    POST /upload-url        { url } CMI blog link -> { filename, article }
    POST /step1   { filename, article, sponsor_index } -> { token, run_token, orient, candidates, own_market }
                  Step 1: identify the market. Orient (LLM) + CMI catalog match only — no web
                  search yet, since the human hasn't confirmed a market to search for.
                  own_market is the market the article itself is about (external_reports.
                  own_market), shown on the merged Market & Reports screen.
    POST /reports/fetch   { run_token, kind: "cmi"|"competitor", ... } -> { kind, report, fact_sheet, report_mode, warnings, confirmed }
                  Step 2 (Reports): read one tab's chosen report into a fact sheet.
    POST /reports/cmi_choice { run_token, report_id, cmi_report_url } -> the stored choice (restored by GET /run)
    POST /reports/competitor_choice { run_token, market, found_url, link } -> the stored choice (restored by GET /run)
    POST /reports/confirm { run_token, kind?, fact_sheet_edits } -> same shape, confirmed: true
                  Step 2 (Reports): apply the editor's edits to the fact sheet and confirm it.
    POST /evidence (alias /step2) { run_token } -> { report, hits, fact_sheet, demand, publisher, ... }
                  Step 3 (Evidence): search the market from the CONFIRMED fact sheet; refuses without one.
    POST /step3   { run_token }              -> { selection, evidence }
                  Step 3: fetch market report facts. Call 2 (LLM) selects usable evidence from
                  the Step 2 web hits, scoped to the confirmed report.
    POST /step4   { run_token }              -> { title, sections }
                  Step 4: write the report. Call 3 (LLM).
    POST /finalize { run_token }             -> { result }
    GET  /run/{run_token}                    -> full run snapshot, for resuming after a page reload
    GET  /download/{filename}                -> revised .docx
    GET  /health                              -> { status }

Runs are stateful: ``/step1`` creates a run token holding the article,
sponsor paragraph, orient output, and candidates; later steps resume from
that token. The human confirmations (sponsor paragraph, report choice,
continue-after-each-step) live in the frontend — the backend only executes
one gated step per request.

Run with (from this directory)::

    uvicorn main:app --port 8000

Requires the root ``.env`` (``DEEPSEEK_API_KEY`` plus optional ``LLM_*`` settings).
The report catalog comes from ``catalog.sqlite`` alongside the code (built from
Postgres by ``scripts/export_catalog_sqlite.py``) — no live database needed.
"""

import functools
import json
import logging
import os
import re
import secrets
import signal
import sqlite3
import threading
import time
from contextlib import contextmanager, nullcontext
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from io import BytesIO
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

import spelling
import blog_fetch
import checks
import canvas
import clients as clients_mod
import config
import demand
import evidence_call
import external_reports
import facts
import faqs
import forecast_period
import freshness
import keyword_research
import llm
import pipeline
import planning
import recheck as recheck_mod
import prompts
import publisher
import reports
import run_store
import search
import sections as ev_sections
import sopcheck
import telemetry
import variance
import writer
from topic_gap import engine as topic_engine, evidence as topic_evidence, write as topic_write, finalize as topic_finalize
from topic_gap import passages as topic_passages
from topic_gap import market_sheet
from docx_io import OUTPUT_DIR, Link, Paragraph, SourceArticle, read_docx
from llm import LLMError
from pipeline import PipelineError
from reports import LiveFetchError
from pipeline_log import new_run_logger

log = logging.getLogger("revamp")

MAX_UPLOAD_BYTES = 20 * 1024 * 1024  # .docx guest blogs are KBs; 20MB is generous headroom
RUN_TTL_S = 6 * 3600  # run tokens expire after 6h of disuse

_CMI_LINK_RE = re.compile(prompts.CMI_LINK_PATTERN)


# ---------------------------------------------------------------- app

app = FastAPI(title="CMI Blog Revamp Agent")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # local UI (file://, live-server, or served below) + API on :8000
    allow_methods=["*"],
    allow_headers=["*"],
)

# Fire-and-forget usage telemetry (see telemetry.py): one app_started per server launch, plus
# a run_completed at the end of every /finalize. Silent no-op unless MONITOR_URL is configured;
# configured from env or the baked bpk module, exactly like the DeepSeek key.
telemetry.emit_app_started()
telemetry.flush_outbox_on_start()

# Saved runs (run_store: the runs/ dir) are pruned once per server launch; never let a bad file or
# an unreadable directory stop the app from starting.
try:
    run_store.cleanup()
except Exception:
    log.warning("[run_store] startup cleanup failed", exc_info=True)


# ---------------------------------------------------------------- auto-shutdown when the browser tab closes
# Active only when start.bat launches the server (CMI_AUTOSHUTDOWN=1), so a developer running
# uvicorn by hand, tests, and CI never get a server that stops itself. The page sends a heartbeat
# every few seconds (and a "closing" beacon on pagehide); once no tab has been seen for a short
# grace period — and no request is mid-flight — the server exits.

_AUTOSHUTDOWN = os.environ.get("CMI_AUTOSHUTDOWN") == "1"
_TAB_TTL_S = 150        # background tabs get timers throttled to ~1/min; a quiet tab is not a closed one
_EMPTY_GRACE_S = 20     # no tabs left: wait this long (covers a page reload) before stopping
_STARTUP_GRACE_S = 180  # the browser never connected after launch
_tabs: dict[str, float] = {}
_tabs_lock = threading.Lock()
_inflight = 0
# Independent of the heartbeat mechanism: ANY real API call (step1-4, finalize, download, ...)
# proves a tab is genuinely open right now, same as a heartbeat would. Added after a real failure
# where the browser's heartbeat POSTs never registered at all (traced to API_BASE pointing at
# "localhost" while the page itself was opened at "127.0.0.1" — a different origin as far as the
# browser's keepalive-fetch handling is concerned) while ordinary step calls kept working the whole
# time, yet the watchdog still shut the server down mid-session because it only trusted the
# heartbeat's own bookkeeping. This gives it a second, independent signal so one broken channel
# can't take the whole safety check down with it. The heartbeat itself is NOT activity: it already has its own bookkeeping
# (_tabs), and counting it here kept the server up for the whole _TAB_TTL_S after the last tab closed, since every heartbeat
# and the closing beacon itself refreshed this clock.
_last_api_activity = time.time()
_HEARTBEAT_PATH = "/app/heartbeat"


@app.middleware("http")
async def _count_inflight(request, call_next):
    global _inflight, _last_api_activity
    _inflight += 1
    if request.url.path != _HEARTBEAT_PATH:
        _last_api_activity = time.time()
    try:
        return await call_next(request)
    finally:
        _inflight -= 1


@app.post(_HEARTBEAT_PATH)
def heartbeat(tab: str, closing: int = 0) -> dict:
    global _last_api_activity
    with _tabs_lock:
        if closing:
            had_tabs = bool(_tabs)
            _tabs.pop(tab, None)
            # The last tab said goodbye: its recent API calls must not hold the server up for another _TAB_TTL_S. Only when the
            # heartbeat channel was demonstrably working (a tab was registered) — otherwise the API clock is the only signal
            # that some other open tab is alive, and it stays as it is.
            if had_tabs and not _tabs:
                _last_api_activity = 0.0
        else:
            _tabs[tab] = time.time()
    return {"ok": True}


class UserNameIn(BaseModel):
    user_name: str


@app.get("/app/user")
def get_user() -> dict:
    """The name this install reports to the usage dashboard; null until the user has entered one
    (the UI blocks on a name prompt at startup while this is null)."""
    return {"user_name": telemetry.user_name() or None}


@app.post("/app/user")
def set_user(body: UserNameIn) -> dict:
    """Set or change the display name. Persists it locally and tells the dashboard (which keeps the
    current name and the one before it)."""
    try:
        name = telemetry.set_user_name(body.user_name)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    telemetry.emit_name_updated()
    return {"user_name": name}


def _shutdown() -> None:
    log.info("[autoshutdown] no browser tab connected — shutting the server down")
    signal.raise_signal(signal.SIGINT)  # uvicorn's own handler: graceful stop
    time.sleep(8)
    os._exit(0)  # graceful stop didn't take (e.g. Windows signal delivery) — exit anyway


def _watchdog() -> None:
    started = time.time()
    empty_since: float | None = None
    ever_connected = False
    while True:
        time.sleep(2)
        now = time.time()
        with _tabs_lock:
            for t in [t for t, seen in _tabs.items() if now - seen > _TAB_TTL_S]:
                del _tabs[t]
            has_tabs = bool(_tabs)
        # A real API call within the tab TTL counts the same as a heartbeat — see _last_api_activity
        # above for why this independent signal exists.
        recent_activity = (now - _last_api_activity) <= _TAB_TTL_S
        if has_tabs or recent_activity:
            ever_connected, empty_since = True, None
            continue
        if empty_since is None:
            empty_since = now
        idle_since = empty_since if ever_connected else started
        grace = _EMPTY_GRACE_S if ever_connected else _STARTUP_GRACE_S
        if now - idle_since >= grace and _inflight == 0:
            _shutdown()
            return


if _AUTOSHUTDOWN:
    threading.Thread(target=_watchdog, daemon=True, name="autoshutdown").start()
    log.info("[autoshutdown] enabled — the server stops when the last browser tab closes")


# Most error bodies are a plain string detail, read by the frontend with resp.text(). Pipeline
# failures (_pipeline_failure) pass a dict detail instead, carrying a plain-language message and
# error_code for the UI's error banner — those must leave this server as real JSON, not Python's
# str(dict) repr, or the frontend's JSON parse of it silently fails and falls back to garbage text.
@app.exception_handler(HTTPException)
async def _http_exception_as_text(_, exc: HTTPException) -> Response:
    if isinstance(exc.detail, dict):
        return JSONResponse(exc.detail, status_code=exc.status_code)
    return PlainTextResponse(str(exc.detail), status_code=exc.status_code)


@app.exception_handler(RequestValidationError)
async def _validation_error_as_text(_, exc: RequestValidationError) -> PlainTextResponse:
    msgs = "; ".join(
        f"{'.'.join(str(p) for p in e['loc'] if p != 'body') or 'request'}: {e['msg']}"
        for e in exc.errors()
    )
    return PlainTextResponse(f"Invalid request: {msgs}", status_code=400)


@app.exception_handler(Exception)
async def _unhandled_as_text(_, exc: Exception) -> PlainTextResponse:
    log.critical("UNHANDLED EXCEPTION", exc_info=exc)
    return PlainTextResponse(
        "Something went wrong on the server. The details were written to the log — please try again.",
        status_code=500,
    )


# ---------------------------------------------------------------- run store (one entry per gated run, keyed by token)

@dataclass
class RunState:
    filename: str
    article: SourceArticle
    sponsor: Paragraph
    orient: dict
    candidates: list[reports.CatalogEntry]
    logger: logging.Logger
    log_path: Path
    created_at: float = field(default_factory=time.time)
    # When the run was last asked for (_get_run): RUN_TTL_S counts from here, so a run the editor is still working on never
    # expires under them, however long ago it was started.
    last_used: float = field(default_factory=time.time)
    # hits stays unset until Step 2 (web search) runs — and that step now only runs AFTER the
    # human confirms a market, searching for THAT market specifically rather than whichever
    # market the LLM guessed first in Step 1 (its guess and the human's pick can differ).
    report: reports.Report | None = None
    hits: list[search.SearchHit] | None = None
    # claim backing pool from Step 2 ({claim id: candidate pages}) — SELECT consumes it in Step 3.
    claim_pool: dict[str, list[search.SearchHit]] | None = None
    # The claim-backing search starts in Step 1, right after the claims are extracted: it depends only on the article, not
    # on the market the human picks, so it runs while the human reads and confirms. Step 2 collects the result.
    claim_future: "Future | None" = None
    # Subheading questions ({"subheading_questions": [{"id": "Q1", "question": "..."}, ...]}) — harvested
    # AND picked synchronously at the very start of Step 2, right after the market is confirmed (it needs
    # the CONFIRMED market name, unlike claim search), so the evidence search for them (question_evidence,
    # below) can start before/alongside run_search_evidence rather than after the questions are already fixed.
    questions: dict | None = None
    # Evidence pool for those questions ({question id: candidate pages}) — SELECT consumes it in Step 3,
    # the same way claim_pool does for claims.
    question_evidence: dict[str, list[search.SearchHit]] | None = None
    # Report claims ([{"id": "RC1", "claim": "...", "section": "trends"|"subsegment"|"country_us"}, ...]) —
    # extracted synchronously right after the report is fetched in Step 2 (it needs the report's own text,
    # so — like questions — it can only happen here, not in Step 1), so the evidence search for them
    # (report_claim_evidence, below) can start before/alongside run_search_evidence.
    report_claims: list[dict] = field(default_factory=list)
    # Evidence pool for those report claims ({claim id: candidate pages}) — SELECT consumes it in Step 3,
    # the same way claim_pool/question_evidence do.
    report_claim_evidence: dict[str, list[search.SearchHit]] | None = None
    # Long-tail commercial keywords ([{"keyword", "intent", "why"}, ...]) — generated in Step 2 from the
    # confirmed report's own segmentation/companies (an LLM call, no web search); the writer (Step 4)
    # integrates at most 3 of them. Empty when generation failed — an enhancement, never a requirement.
    longtails: list[dict] = field(default_factory=list)
    # Step 2's wall-clock timing ({"total_s", "stages": [{"name", "start_s", "seconds"}, ...]}, see StageTimer);
    # shown on the Step 2 card and written to the run log.
    timings: dict | None = None
    selection: dict | None = None
    evidence: str | None = None
    title: str = ""
    sections: list[dict] = field(default_factory=list)
    evidence_citations: list[dict] = field(default_factory=list)
    faq: list[dict] = field(default_factory=list)
    # ---- market-first chain (v2, config.CMI_CHAIN_V2): Step 2's own products and Step 3/4's handoffs.
    # The old fields above stay readable from either chain; finalize picks run_checks_v2 by plan_inputs.
    fact_sheet: dict | None = None          # facts.run_fact_sheet (+ figure backing), Step 2
    gap_pages: list | None = None           # the figure-gap search's candidate pages, Step 2
    demand: dict | None = None              # run_search_demand; questions get their answerability in Step 3
    publisher: dict | None = None           # publisher.run_publisher_points, Step 2
    plan: dict | None = None                # planning.run_plan (validated + repaired), Step 4
    plan_inputs: planning.PlanInputs | None = None   # the planner's world, built at the end of Step 3
    report_mode: str = "cmi"                # "cmi", "external" or "mixed": which reports the fact sheet was read from
    # topic chain state: "result" (engine output), "pick" (topic ids), "picked" (topic dicts), "hits" ({topic id: [SearchHit]}),
    # "items" (evidence items), "title_basis", "facts_used"
    topic_state: dict = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)   # shown to the editor at the top of Step 2
    client_notes: list[str] = field(default_factory=list)   # what Step 1 left out or merged when it grouped the clients
    clients: list = field(default_factory=list)         # clients.Client: who the paid backlinks belong to (Step 1) and what each offers (Step 2)
    # ---- Step 1 -> Step 2 hand-off, kept so the browser can rehydrate after a page reload:
    # the competitor-report candidates /step2/find_reports found for the picked markets, the
    # markets themselves, and what the editor then fetched at /reports/fetch (CMI report ids and
    # pasted report urls). All read back by GET /run/{run_token}.
    found_reports: list[dict] = field(default_factory=list)          # candidates /step2/find_reports returned
    picked_markets: list[str] = field(default_factory=list)          # the editor's cleaned market picks
    picked_report_ids: list[int] = field(default_factory=list)       # CMI reports the editor picked at /reports/fetch
    picked_urls: list[str] = field(default_factory=list)             # outside report links the editor pasted/ticked
    # ---- Reports step (Step 2): what /reports/fetch built, per tab, and which one the editor confirmed.
    # run.report / run.fact_sheet / run.report_mode always hold the ACTIVE tab's (the one fetched last, or the one /reports/confirm
    # was told to use); report_tabs keeps both ({kind: {"report", "fact_sheet", "report_mode", "warnings"}}) so switching
    # tabs loses neither. The Evidence step (Step 3, POST /step2 or /evidence) refuses to run until fact_sheet_confirmed.
    report_kind: str = ""                   # "cmi" or "competitor": the active tab
    report_tabs: dict[str, dict] = field(default_factory=dict)
    report_warnings: list[str] = field(default_factory=list)   # the active tab's warnings (shown above its fact sheet)
    fact_sheet_confirmed: bool = False
    cmi_choice: dict = field(default_factory=dict)          # the CMI screen's pick: {report_id, cmi_report_url}
    competitor_choice: dict = field(default_factory=dict)   # the Competitor screen's picks: {market, found_url, link}
    # ---- Evidence step (v2): the section layer. The two sub-segments are fixed from the confirmed fact sheet before any news is
    # searched; the plan, the grouped queries and the source groups stay on the run for the log and the editor's view.
    subsegments: list[dict] = field(default_factory=list)       # [{"split", "name", "basis", "id"}]
    section_plan: dict = field(default_factory=dict)            # sections.section_search_plan
    section_queries: dict = field(default_factory=dict)         # {section: [query, ...]} as the model wrote them
    search_groups: list[str] = field(default_factory=list)      # the source groups the query step chose
    step2_timer: "StageTimer | None" = None   # the running Reports/Evidence step's timer: GET /step2/progress reads which stages are live
    canvas: dict = field(default_factory=dict)  # the canvas editor's state (see canvas.state): pending suggestions, history, original, editor_numbers


_RUNS: dict[str, RunState] = {}

# Background work that must outlive the request that started it (the claim-backing search runs while the human chooses a market).
# 3 workers: claim search, question-evidence search and report-claim-evidence search can all be in flight at once in Step 2.
_BACKGROUND = ThreadPoolExecutor(3, thread_name_prefix="background")


class StageTimer:
    """Wall-clock timer for one pipeline step's stages (Step 2's evidence collection). Stages overlap —
    several run on their own threads at once — so each is timed from its own start to its own end,
    with its start offset from the step's start; the step's total is real elapsed time, NOT the sum.
    Every finished stage is logged as it ends, so the run log shows where the time went live."""

    def __init__(self, logger: logging.Logger, label: str) -> None:
        self._logger, self._label = logger, label
        self._t0 = time.perf_counter()
        self._lock = threading.Lock()
        self._stages: list[dict] = []
        self._active: list[str] = []

    @contextmanager
    def stage(self, name: str):
        start = time.perf_counter()
        with self._lock:
            self._active.append(name)
        try:
            yield
        finally:
            seconds = time.perf_counter() - start
            with self._lock:
                self._active.remove(name)
                self._stages.append({"name": name, "start_s": round(start - self._t0, 1), "seconds": round(seconds, 1)})
            self._logger.info(f"[timing] {self._label} / {name}: {seconds:.1f}s (started at +{start - self._t0:.1f}s)")

    def progress(self) -> dict:
        """Which stages are running right now and which have finished (what the page shows while Step 2 works)."""
        with self._lock:
            return {"active": list(self._active), "done": [s["name"] for s in self._stages]}

    def summary(self) -> dict:
        total = round(time.perf_counter() - self._t0, 1)
        with self._lock:
            stages = sorted(self._stages, key=lambda s: s["start_s"])
        self._logger.info(
            f"[timing] {self._label} TOTAL: {total:.1f}s — " + "; ".join(f'{s["name"]} {s["seconds"]}s' for s in stages)
        )
        return {"total_s": total, "stages": stages}


def _start_claim_search(orient: dict, logger: logging.Logger) -> "Future | None":
    claims = pipeline.orient_claims(orient)
    if not claims:
        return None

    def work() -> dict:
        try:
            return pipeline.run_claim_evidence(claims, logger)
        except Exception:  # claim backing is best-effort: a failure here must never fail the run
            logger.warning("[claim-search] failed; the draft will treat every claim as unbacked", exc_info=True)
            return {}

    return _BACKGROUND.submit(work)


def _harvest_and_select_questions(market_name: str, orient: dict, report: reports.Report, logger: logging.Logger) -> dict:
    """Draft the final subheading questions (the model writes them from the report; the autocomplete
    harvest they used to be picked from is disconnected — see pipeline.run_draft_questions), right after the market is
    confirmed and before the market web search starts — so the questions are already fixed by the
    time _start_question_evidence_search below runs, and that evidence search can overlap the
    general market search instead of running after it. Best-effort: a failure here must never fail
    the run, since the question pool is an enhancement, not a requirement."""
    try:
        return pipeline.run_draft_questions(market_name, orient, report, logger)
    except Exception:
        logger.warning("[intent] question harvest/selection failed; no subheading questions will be offered", exc_info=True)
        return {"subheading_questions": []}


def _start_question_evidence_search(questions: list[dict], logger: logging.Logger, timer: "StageTimer | None" = None) -> "Future":
    def work() -> dict:
        try:
            with (timer.stage("Question evidence search") if timer else nullcontext()):
                return pipeline.run_question_evidence(questions, logger)
        except Exception:  # best-effort, like claim search: a failure here must never fail the run
            logger.warning("[question-search] failed; chosen questions will be answered with no outside evidence", exc_info=True)
            return {}

    return _BACKGROUND.submit(work)


def _extract_report_claims(market_name: str, report: reports.Report, logger: logging.Logger) -> list[dict]:
    """Extract the report's own trends/subsegment/country_us claims SYNCHRONOUSLY, right after the
    report is fetched and before the market web search starts — so the claims are already fixed by
    the time _start_report_claim_evidence_search below runs, and that evidence search can overlap
    the general market search instead of running after it. Best-effort: a failure here must never
    fail the run, since this evidence is an enhancement, not a requirement."""
    try:
        return pipeline.run_report_claims(market_name, report, logger)
    except Exception:
        logger.warning("[report-claims] extraction failed; no report-claim evidence will be gathered", exc_info=True)
        return []


def _start_report_claim_evidence_search(claims: list[dict], logger: logging.Logger, timer: "StageTimer | None" = None) -> "Future":
    def work() -> dict:
        try:
            with (timer.stage("Report-claim evidence search") if timer else nullcontext()):
                return pipeline.run_report_claim_evidence(claims, logger)
        except Exception:  # best-effort, like claim search: a failure here must never fail the run
            logger.warning("[report-claim-search] failed; report claims will be used with no outside corroboration", exc_info=True)
            return {}

    return _BACKGROUND.submit(work)


def _extract_longtails(market_name: str, report: reports.Report, orient: dict, logger: logging.Logger) -> list[dict]:
    """Resolve the long-tail keyword candidates for the CONFIRMED market (see
    pipeline.resolve_longtails): reuse the Step 1 orient candidates when the human confirmed the
    model's default pick, regenerate (one small call) when they picked a different report.
    Best-effort: a failure here just means no long-tail keywords this run."""
    return pipeline.resolve_longtails(market_name, report, orient, logger)


def _prune_runs() -> None:
    """Drop runs unused for RUN_TTL_S (and the least recently used beyond 200). A run reached the disk at every step
    (_persist_run), so a dropped run is restored by _get_run when its token comes back; its cost tracker is freed here."""
    now = time.time()
    dropped = [t for t, r in _RUNS.items() if now - r.last_used > RUN_TTL_S]
    for token in dropped:
        llm.drop_run_cost(_RUNS.pop(token).logger)
    while len(_RUNS) > 200:  # hard cap: drop the least recently used
        llm.drop_run_cost(_RUNS.pop(min(_RUNS, key=lambda t: _RUNS[t].last_used)).logger)


def _persist_run(token: str, run: RunState) -> bool:
    """Save a run's saveable fields to disk (run_store), so it survives a server restart or its
    RUN_TTL_S expiry — called after every step that changes the run (step 1, the reports picks and
    confirm, each /stepN, finalize) and every canvas edit. Best-effort: a failed save never touches
    the run in memory."""
    return run_store.save(token, run)


def _restore_run(token: str) -> RunState | None:
    """Rebuild an in-memory run from run_store's saved fields, with a fresh logger. None when
    nothing was saved for this token."""
    data = run_store.load(token)
    if not data:
        return None
    data = dict(data)
    logger, log_path = new_run_logger(label="restored")
    run = RunState(
        filename=data.pop("filename", "restored.docx"),
        article=data.pop("article", None) or SourceArticle(title="", paragraphs=[]),
        sponsor=data.pop("sponsor", None) or Paragraph(index=0, text=""),
        orient=data.pop("orient", None) or {},
        candidates=data.pop("candidates", None) or [],
        logger=logger, log_path=log_path,
    )
    for name, value in data.items():
        setattr(run, name, value)
    return run


def _get_run(token: str | None) -> RunState:
    if not token:
        raise HTTPException(400, "Missing run_token — start from Step 1 first.")
    run = _RUNS.get(token)
    if run is not None:
        run.last_used = time.time()
        return run
    # Not in memory: either this server restarted, or the run outlived RUN_TTL_S. A finished run
    # was saved to disk (run_store) by /finalize and by every canvas edit, so restore it and the
    # editor can keep working on it.
    run = _restore_run(token)
    if run is None:
        raise HTTPException(404, "Unknown or expired run. Please start a new run from Step 1.")
    log.info(f"[run_store] restored run {token[:8]}…")
    _RUNS[token] = run
    return run


def _classify_failure(exc: Exception) -> tuple[str, str]:
    """(error_code, plain-language message) for a pipeline failure — shown to the end user
    in the UI, who isn't expected to understand stack traces or library exception text.
    The technical str(exc) is shown alongside it (collapsed) for them to copy into a bug report."""
    if isinstance(exc, LiveFetchError):
        return "live_fetch_failed", (
            "Couldn't load the live report page on coherentmarketinsights.com — it may be "
            "temporarily down or blocking automated requests. Try again in a minute, or pick a "
            "different report."
        )
    if isinstance(exc, LLMError):
        if "timed out" in str(exc):
            return "llm_timeout", "The writing model took too long to respond. Please try this step again."
        if "empty reply" in str(exc):
            return "llm_busy", "The AI service is busy right now and sent back an empty answer. Please wait a few minutes and try this step again."
        return "llm_error", "The writing model returned an error or an unusable response. Please try this step again."
    if isinstance(exc, sqlite3.Error):
        return "database_error", "Couldn't reach the report database. Please try again shortly."
    if isinstance(exc, PipelineError):
        if "No CMI report matched" in str(exc):
            return "no_report_match", (
                "No CMI report in the catalog matches this article's market closely enough. "
                "This article may need a report added to the catalog, or a different sponsor "
                "paragraph/market to be considered."
            )
        return "pipeline_error", "The pipeline couldn't produce a usable result at this step. Please try again."
    return "unknown_error", "Something went wrong on this step."


def _pipeline_failure(logger: logging.Logger, where: str, exc: Exception) -> HTTPException:
    logger.critical(f"PIPELINE FAILED at {where}", exc_info=exc)
    error_code, message = _classify_failure(exc)
    return HTTPException(500, {
        "error_code": error_code,
        "message": message,
        "where": where,
        "technical": str(exc) or repr(exc),
    })


def _draft_word_count(sections: list[dict] | None) -> int:
    """Words in a draft's paragraphs (same counting the pipeline's own checks use)."""
    return sum(pipeline._word_count(p) for s in (sections or []) for p in (s.get("paragraphs") or []))


def _doc_title(article, filename: str) -> str:
    """The uploaded document's title for telemetry: the same across every run of one document. A short or
    link-like title is shared by many documents, so the filename is added. Never raises."""
    title = " ".join((getattr(article, "title", None) or "").split())
    filename = filename or ""
    if not title:
        return filename
    if filename and (len(title.split()) < 4 or "://" in title):
        return f"{title[:120]} ({filename})"
    return title


def _emit_run_completed(run: RunState, run_token: str, status: str, started: float,
                        title: str, sections: list[dict] | None,
                        totals: dict | None = None) -> None:
    """One telemetry run_completed for /finalize; `started` is the run's own start (like run_progress), so duration_s is the
    whole run's, not finalize's alone. Fire-and-forget (telemetry.send never
    raises or blocks); the totals snapshot must have been taken BEFORE run_cost_summary()
    popped the tracker, so it's passed in for the success path. Like run_progress it carries only
    what was spent since the previous report (llm.run_cost_delta), because the dashboard sums them."""
    if totals is None:
        totals = llm.run_cost_delta(run.logger)  # error path: tracker is still in place
    try:
        telemetry.emit_run_completed(
            run_id=run_token,
            title=title or run.title or run.filename,
            doc_title=_doc_title(run.article, run.filename),
            word_count=_draft_word_count(sections) if sections is not None else None,
            status=status,
            duration_s=round(time.time() - started, 1),
            cost_usd=totals.get("cost_usd"),
            prompt_tokens=totals.get("prompt_tokens", 0),
            completion_tokens=totals.get("completion_tokens", 0),
            cached_tokens=totals.get("cached_tokens", 0),
        )
    except Exception:
        pass


def _emit_progress(logger: logging.Logger, run_id: str, title: str, step: str, started: float,
                   only_if_spent: bool = False, doc_title: str = "") -> None:
    """Tell the dashboard a pipeline step ended and what it cost (only the LLM calls made since the
    last report). Called for failed steps too: a step that errors out has still spent money
    (only_if_spent skips the report when not a single call was made, e.g. a step rejected by
    validation). Telemetry must never affect the pipeline, so nothing in here may raise."""
    try:
        if not telemetry.configured():
            return
        totals = llm.run_cost_delta(logger)
        if only_if_spent and not totals.get("calls"):
            return
        telemetry.emit_run_progress(
            run_id=run_id,
            title=title,
            doc_title=doc_title,
            step=step,
            duration_s=round(time.time() - started, 1),
            cost_usd=totals.get("cost_usd"),
            prompt_tokens=totals.get("prompt_tokens", 0),
            completion_tokens=totals.get("completion_tokens", 0),
            cached_tokens=totals.get("cached_tokens", 0),
        )
    except Exception:
        pass


def _reports_step(step: str, *, quiet_if_free: bool = False):
    """Decorator for the /stepN endpoints (the run already exists): when the step returns OR raises,
    send a run_progress event with the cost it incurred. A run abandoned after step 2 is therefore on
    the dashboard, with its real cost, instead of only appearing if /finalize is ever reached.
    A step that succeeded is also saved to disk, so the run survives a restart or its RUN_TTL_S.
    quiet_if_free skips the report of a successful call that spent nothing (an endpoint that mostly returns a saved result)."""
    def decorate(fn):
        @functools.wraps(fn)
        def wrapper(req):
            succeeded = False
            try:
                result = fn(req)
                succeeded = True
                return result
            finally:
                token = getattr(req, "run_token", None) or ""
                run = _RUNS.get(token)
                if run is not None and succeeded:
                    _persist_run(token, run)
                if run is not None:
                    _emit_progress(run.logger, token, run.title or run.article.title or run.filename, step,
                                   run.created_at, only_if_spent=quiet_if_free or not succeeded,
                                   doc_title=_doc_title(run.article, run.filename))
        return wrapper
    return decorate


# ---------------------------------------------------------------- serialization (frontend shapes; camelCase where the UI expects it)

def _link_dict(link: Link) -> dict:
    return {"anchor": link.anchor, "url": link.url, "isExternal": link.is_external, "isClientLink": link.is_client_link}


def _paragraph_dict(p: Paragraph) -> dict:
    return {"index": p.index, "text": p.text, "links": [_link_dict(l) for l in p.links]}


def _article_dict(article: SourceArticle) -> dict:
    return {
        "title": article.title,
        "paragraphs": [_paragraph_dict(p) for p in article.paragraphs],
    }


def _candidate_dict(c: reports.CatalogEntry) -> dict:
    return {"news_id": c.news_id, "keyword": c.keyword, "url": c.url, "tier": c.tier}


def _exact_cmi(orient: dict) -> reports.CatalogEntry | None:
    """The CMI catalog report that names the article's own market exactly, else None (near matches are never offered)."""
    own = external_reports.own_market(orient)
    hits = reports.find_named(own) if own else []
    return hits[0] if hits else None


def _hit_dict(h: search.SearchHit) -> dict:
    return {
        "title": h.title,
        "snippet": h.snippet,
        "url": h.url,
        "source": h.source,
        "date": h.date.isoformat() if h.date else None,
        "is_news": h.is_news,
        "excerpt": h.excerpt,
        "scope": h.scope,
        "claim_id": h.claim_id,
        "sections": list(h.sections),
    }


def _claim_hits_dict(pool: dict[str, list[search.SearchHit]] | None) -> dict:
    """{claim id: [candidate pages the claim-backing search kept]} for the UI (Step 2 and a reloaded run)."""
    return {
        cid: [
            {"title": h.title, "url": h.url, "source": h.source or h.host, "snippet": h.snippet,
             "date": h.date.isoformat() if h.date else None}
            for h in hits
        ]
        for cid, hits in (pool or {}).items()
    }


def _report_dict(r: reports.Report) -> dict:
    return {
        "news_id": r.news_id, "name": r.name, "url": r.url,
        # The same text the writer actually reads (run_write's _report_text pulls this same key) —
        # shown in Step 3 so a human can check what the draft will be grounded in, not just the
        # report's name/link. Previously fetched and used but never sent to the frontend at all.
        "text": r.sections.get("live_report_page", ""),
    }


def _client_dicts(run: RunState) -> list[dict]:
    """The run's clients for the UI: each with its links, what its own page says it offers, and the notes the editor should read."""
    return [{**c.to_dict(), "notes": clients_mod.brief_notes(c)} for c in run.clients]


def _segment_dicts(text: str, sponsor: Paragraph, report_url: str | None) -> list[dict]:
    """Expand a written paragraph's placeholders into the same (text, url) segments
    ``RevampResult.segments()`` uses for the .docx — the JSON UI renders real hyperlinks too,
    so it needs the URLs, not flattened plain text. Delegated to pipeline.expand_segments so the
    preview, the docx and the checks cannot disagree about where an inline placeholder resolves."""
    return [{"text": t, "url": u} for t, u in pipeline.expand_segments(text, sponsor, report_url)]


def _display_sections(
    sections: list[dict], sponsor: Paragraph, report_url: str | None,
    primary_kw: str | None = None, secondary_plan: list[tuple[str, str]] = (),
    longtails: list[str] = (), counts: dict | None = None,
    tertiary_terms: list[str] = (), topic_secondary: list[tuple[str, str]] = (),
) -> list[dict]:
    """`counts`, when given, is filled with the keyword use counts that the highlighting itself found
    ({"primary": n, "secondary": {kw: n}, "longtail": {phrase: n}, "tertiary": {term: n}}) — the SAME
    spans the reader sees highlighted, so the legend at the top of the page can never disagree with
    the marks in the text. `tertiary_terms` (the market-first chain's related search terms) are marked
    as a literal word-group; the old chain leaves it empty. `topic_secondary` ([(phrase, topic_id)]) are
    the topic chain's per-topic secondary phrases, highlighted only in the section of their own topic."""
    out = []
    for s in sections:
        # Only the secondary keywords TAGGED FOR this section are eligible to highlight in it — a
        # keyword's words showing up by coincidence in an unrelated section (or the market name
        # appearing without that keyword's own suffix nearby) is not a confirmed use of it, just a
        # false positive. See _apply_keyword_spans for how each one is matched within this section.
        section_secondary = [(kw, pipeline._keyword_suffix(kw)) for kw, sec in secondary_plan
                              if sec in s.get("sop", [])]
        section_topic = [kw for kw, tid in topic_secondary if tid in s.get("sop", [])]
        paragraphs = []
        for p in s.get("paragraphs", []):
            segs = _segment_dicts(p, sponsor, report_url)
            if primary_kw:
                segs = _apply_keyword_spans(segs, primary_kw, section_secondary, longtails, counts,
                                            tertiary_terms=tertiary_terms, topic_phrases=section_topic)
            paragraphs.append(segs)
        out.append({"heading": s.get("heading", ""), "paragraphs": paragraphs})
    return out




def _apply_keyword_spans(
    segments: list[dict], primary_kw: str, section_secondary: list[tuple[str, str]],
    longtails: list[str] = (), counts: dict | None = None,
    tertiary_terms: list[str] = (), topic_phrases: list[str] = (),
) -> list[dict]:
    """Highlights the primary keyword's exact text, plus each SECTION-SCOPED secondary keyword's
    suffix word (only the keywords actually tagged for the section this paragraph belongs to —
    see _display_sections). A secondary keyword's words may be reordered and split across a
    sentence (see WRITE_USER's REORDER rule), so a tight literal-phrase match finds almost nothing
    real; checks.secondary_keyword_spans_in_paragraph instead requires the market's own words and
    the suffix's own words to each appear SOMEWHERE in the paragraph, which matches how the
    backend's own coverage check judges a secondary keyword as used (see pipeline._keyword_stats) —
    the highlight should show the reader the same thing the pipeline itself credited, not a
    stricter standard that silently finds nothing on genuinely well-written paragraphs."""
    plain = "".join(s["text"] for s in segments)

    # Pass 1: stake out the primary keyword's own EXACT, literal occurrences first (a plain
    # case-insensitive substring search, not the concept matcher) — these are always correct and
    # always win, since the primary keyword is never reworded and its exact text is the one thing
    # every CMI_LINK anchor and every full market-name mention actually is.
    taken: list[str | None] = [None] * len(plain)
    low_plain = plain.lower()
    if counts is not None:
        counts.setdefault("primary", 0)
        counts.setdefault("secondary", {})
        counts.setdefault("longtail", {})
    if primary_kw:
        low_phrase = primary_kw.lower()
        pos = 0
        while (i := low_plain.find(low_phrase, pos)) != -1:
            for k in range(i, i + len(low_phrase)):
                taken[k] = "primary"
            pos = i + len(low_phrase)
            if counts is not None:
                counts["primary"] += 1

    # Pass 1b: long-tail phrases, literal, in every section. Staked out BEFORE the secondary keywords
    # so a phrase that happens to contain a secondary keyword's suffix word stays one long-tail mark
    # (the secondary pass trims around it); the primary keyword's own text still wins on any overlap.
    # When no tight light-glued stretch exists in the paragraph, the loose per-word matcher is the
    # fallback: a phrase is a topic to cover, so each content word's own span is marked (label
    # unchanged) and the phrase counts as one use, not one per word.
    def _mark_phrase(phrase: str, label: str) -> None:
        marks = checks.longtail_spans(plain, phrase)
        if marks:
            for start, end in marks:
                free = [k for k in range(start, end) if taken[k] is None]
                if not free:
                    continue  # entirely inside the primary keyword's text — not a separate use
                for k in free:
                    taken[k] = label
                if counts is not None:
                    counts[label][phrase] = counts[label].get(phrase, 0) + 1
            return
        loose = checks.keyword_words_in_sentence(plain, phrase)
        counted = False
        for start, end in loose or []:
            free = [k for k in range(start, end) if taken[k] is None]
            if not free:
                continue
            for k in free:
                taken[k] = label
            if counts is not None and not counted:
                counts[label][phrase] = counts[label].get(phrase, 0) + 1
            counted = True

    for phrase in longtails:
        _mark_phrase(phrase, "longtail")

    # Pass 1b2: a topic's secondary keyword is a whole searched phrase with no market-plus-suffix form, so
    # it is matched like a long-tail phrase but labelled secondary, and only in its own topic section.
    for phrase in topic_phrases:
        _mark_phrase(phrase, "secondary")

    # Pass 1c: the market-first chain's tertiary (related) search terms, marked as a plain
    # case-insensitive word-group fill — a tertiary term is a loosely related phrase the writer
    # used naturally, never restated verbatim from the plan, so the concept matcher used for
    # secondary keywords above (§ market words + suffix words) has no suffix to anchor one.
    for term in tertiary_terms:
        if counts is not None:
            counts.setdefault("tertiary", {})
        low_term = term.lower()
        pos = 0
        while (i := low_plain.find(low_term, pos)) != -1:
            if all(taken[k] is None for k in range(i, i + len(low_term))):
                for k in range(i, i + len(low_term)):
                    taken[k] = "tertiary"
                if counts is not None:
                    counts["tertiary"][term] = counts["tertiary"].get(term, 0) + 1
            pos = i + len(low_term)

    # Pass 2: each section-scoped secondary keyword's suffix word fills in whatever's left, but
    # TRIM at any cell the primary pass already claimed instead of discarding the whole match — a
    # secondary keyword's suffix can legitimately sit right next to the primary keyword's own text.
    # When the strict one-stretch match finds nothing, the loose per-word matcher is the fallback
    # (checks.secondary_keyword_loose_spans, same market-anchor gate): each content word's own span
    # is marked with the same label, and the keyword counts as one use, not one per word.
    for kw, suffix in section_secondary:
        spans = checks.secondary_keyword_spans_in_paragraph(plain, primary_kw, suffix)
        loose = False
        if not spans:
            spans = checks.secondary_keyword_loose_spans(plain, primary_kw, suffix)
            loose = bool(spans)
        counted = False
        for start, end in spans:
            if all(taken[k] is not None for k in range(start, end)):
                continue  # wholly covered by the primary/long-tail marks — nothing of it is shown, so it is not counted
            if counts is not None and not (loose and counted):
                counts["secondary"][kw] = counts["secondary"].get(kw, 0) + 1
            counted = True
            i = start
            while i < end:
                if taken[i] is not None:
                    i += 1
                    continue
                j = i
                while j < end and taken[j] is None:
                    j += 1
                for k in range(i, j):
                    taken[k] = "secondary"
                i = j

    out: list[dict] = []
    pos = 0
    for seg in segments:
        seg_len = len(seg["text"])
        seg_start = pos
        i = 0
        while i < seg_len:
            label = taken[seg_start + i]
            j = i + 1
            while j < seg_len and taken[seg_start + j] == label:
                j += 1
            piece = {"text": seg["text"][i:j], "url": seg.get("url")}
            if label:
                piece["kw"] = label
            out.append(piece)
            i = j
        pos += seg_len
    return out


# ---------------------------------------------------------------- request models

class LinkIn(BaseModel):
    anchor: str = ""
    url: str


class ParagraphIn(BaseModel):
    index: int
    text: str
    links: list[LinkIn] = Field(default_factory=list)


class ArticleIn(BaseModel):
    title: str
    paragraphs: list[ParagraphIn]


class Step1Request(BaseModel):
    filename: str = "upload.docx"
    article: ArticleIn
    sponsor_index: int | None = None
    # The paragraphs carrying the clients' paid backlinks, one per client (several clients in one post are all kept).
    # When sent, it replaces sponsor_index.
    sponsor_indexes: list[int] = Field(default_factory=list)
    # Which clients the editor ticked (their domains); a paragraph holding links of several clients then keeps only these.
    client_hosts: list[str] = Field(default_factory=list)


class Step2Request(BaseModel):
    """The Evidence step (POST /step2, alias POST /evidence): it reads the confirmed fact sheet off the run, so it takes
    no report choice any more (those fields of the old Step 2 now belong to ReportsFetchRequest)."""
    run_token: str | None = None


class ReportsFetchRequest(BaseModel):
    """POST /reports/fetch: one tab's report choice. kind "cmi" reads report_ids / cmi_report_url, kind "competitor" reads
    markets / report_urls / url_markets; the other tab's fields are ignored."""
    run_token: str | None = None
    kind: Literal["cmi", "competitor"]
    # R1/R2: the editor ticks at most ONE CMI report (the first id wins). The dedicated CMI report link is a CMI pick of its
    # own: a catalog report becomes the picked report, any other CMI page is read as a CMI page. Both are used ALONE (R3).
    report_ids: list[int] = Field(default_factory=list)
    cmi_report_url: str = ""
    # Competitor tab: the ONE market the editor picked (R1: never plural; a list for compatibility, only the first is used)
    # and/or the report links they ticked or pasted. Ticking nothing and adding nothing means: find the market's report on
    # the internet. url_markets maps each link to the market it was found for (from /step2/find_reports). CMI links are
    # refused here.
    markets: list[str] = Field(default_factory=list)
    report_urls: list[str] = Field(default_factory=list)
    url_markets: dict[str, str] = Field(default_factory=dict)
    # Competitor tab only: no report exists for the market, so the editor builds the fact sheet themselves (an empty sheet
    # for the picked market that they fill in; no report is read, searched or linked).
    own_sheet: bool = False


class ReportsConfirmRequest(BaseModel):
    """POST /reports/confirm: the editor's edits to the active fact sheet (the shapes facts.apply_editor_edits documents,
    empty when they changed nothing) and, optionally, which tab's sheet to confirm when it is not the one fetched last."""
    run_token: str | None = None
    kind: Literal["cmi", "competitor"] | None = None
    fact_sheet_edits: dict = Field(default_factory=dict)


class CheckReportUrlRequest(BaseModel):
    run_token: str | None = None
    url: str = ""
    # The market the editor picked for this link, when it was one of the found candidates; empty for a link they pasted.
    market: str = ""
    # True when the link came from the CMI report link box: only coherentmarketinsights.com pages are accepted there.
    cmi: bool = False


class Step3Request(BaseModel):
    run_token: str | None = None


class Step4Request(BaseModel):
    run_token: str | None = None


class FinalizeRequest(BaseModel):
    run_token: str | None = None


def _rebuild_article(data: ArticleIn) -> SourceArticle:
    return SourceArticle(
        title=data.title,
        paragraphs=[
            Paragraph(
                index=p.index,
                text=p.text,
                links=[Link(anchor=li.anchor or "", url=li.url) for li in p.links],
            )
            for p in data.paragraphs
        ],
    )


# ---------------------------------------------------------------- routes

@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


@app.post("/dev/seed-run")
def dev_seed_run() -> dict:
    """DEV ONLY — loads devtools/fixture.json (captured by capture_fixture.py) into a real
    RunState, pre-populated through Step 3 (report + hits + selection already set), so the
    real frontend can resume straight into Step 4 without re-running orient/catalog-match/
    web-search/select or paying for their LLM/DDGS calls. Lets you iterate on WRITE_SYSTEM/
    WRITE_USER through the actual UI instead of only via devtools/replay_write.py."""
    fixture_path = Path(__file__).parent / "devtools" / "fixture.json"
    if not fixture_path.is_file():
        raise HTTPException(404, "No fixture found — run devtools/capture_fixture.py first.")
    fixture = json.loads(fixture_path.read_text())

    article = _rebuild_article(ArticleIn(**fixture["article"]))
    sponsor = next(p for p in article.paragraphs if p.index == fixture["sponsor"]["index"])
    candidates = [reports.CatalogEntry(**c) for c in fixture["candidates"]]
    report = reports.Report(**fixture["report"])
    report.sections["live_report_page"] = freshness.strip_stale_developments(report.sections["live_report_page"])[0]

    def _hit_from(d: dict) -> search.SearchHit:
        d = dict(d)
        d["date"] = datetime.fromisoformat(d["date"]) if d["date"] else None
        return search.SearchHit(**d)

    hits = [_hit_from(h) for h in fixture["hits"]]

    logger, log_path = new_run_logger(label="dev-seed")
    logger.info(f"[dev-seed] loaded fixture: report={report.name!r}, {len(hits)} hits")

    _prune_runs()
    token = secrets.token_hex(16)
    _RUNS[token] = RunState(
        filename=fixture.get("original_filename", "upload.docx"),
        article=article, sponsor=sponsor, orient=fixture["orient"],
        candidates=candidates, logger=logger, log_path=log_path,
        report=report, hits=hits, selection=fixture["selection"], evidence=fixture["evidence"],
    )
    logger.info(f"[dev-seed] run token {token[:8]}… ready, ff to Step 4")
    return {"run_token": token, "nav": "step4"}


@app.post("/upload")
async def upload(file: UploadFile = File(...)) -> dict:
    name = file.filename or "upload.docx"
    if not name.lower().endswith(".docx"):
        raise HTTPException(400, "Please upload a Word document (.docx).")
    raw = await file.read()
    if len(raw) > MAX_UPLOAD_BYTES:
        raise HTTPException(400, "File too large — please upload a .docx under 20MB.")
    if not raw:
        raise HTTPException(400, "Uploaded file is empty.")
    try:
        article = read_docx(BytesIO(raw))
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"filename": Path(name).name, "article": _article_dict(article)}


class BlogUrlRequest(BaseModel):
    url: str


@app.post("/upload-url")
def upload_url(req: BlogUrlRequest) -> dict:
    """Reads a blog already published on CMI's site, in the same shape /upload returns for a .docx, so the client links are found the same way."""
    try:
        article = blog_fetch.fetch_cmi_blog(req.url)
    except ValueError as e:
        raise HTTPException(400, str(e))
    name = re.sub(r'[\\/:*?"<>|]+', "", article.title).strip()[:120] or "cmi-blog"
    return {"filename": f"{name}.docx", "article": _article_dict(article)}


@app.post("/sop-check")
async def sop_check(file: UploadFile = File(...)) -> dict:
    """Checks a finished draft against the SOP rules that can be judged from its own text. Standalone:
    it touches no run state and makes no LLM or network call."""
    name = file.filename or "draft.docx"
    if not name.lower().endswith(".docx"):
        raise HTTPException(400, "Please upload a Word document (.docx).")
    raw = await file.read()
    if len(raw) > MAX_UPLOAD_BYTES:
        raise HTTPException(400, "File too large — please upload a .docx under 20MB.")
    if not raw:
        raise HTTPException(400, "Uploaded file is empty.")
    try:
        result = sopcheck.check_draft(raw)
    except Exception as e:
        logging.getLogger(__name__).error(f"sop-check could not read {name}: {type(e).__name__}: {e}", exc_info=True)
        raise HTTPException(400, "This file could not be read as a Word document (.docx). "
                                 "If it came from Google Docs or an older .doc file, re-save it as .docx and try again.")
    return {"filename": Path(name).name, **result}


@app.post("/step1")
def step1(req: Step1Request) -> dict:
    """Step 1: identify the market. Orient (LLM) + catalog match only — no web search yet, since
    the human hasn't confirmed a market to search for. Fast: no DDGS calls on this request."""
    article = _rebuild_article(req.article)
    indexes = list(req.sponsor_indexes) or ([req.sponsor_index] if req.sponsor_index is not None else [])
    if not indexes:
        raise HTTPException(400, "No sponsor paragraph selected.")
    try:
        client_list, client_notes = clients_mod.build_clients(article, indexes, hosts=req.client_hosts)
    except ValueError as e:
        raise HTTPException(400, str(e))
    if not config.CLIENT_REWRITE and len(client_list) > 1:
        client_notes.append("The word-for-word placement carries one client only: the first client is kept.")
        client_list = client_list[:1]
    first = client_list[0].paragraph
    # The run's sponsor paragraph is the first client's. Its links also hold every other client's link, so everything that keeps
    # the clients' own sites out of the evidence (search hosts, brand terms) covers all of them without further change.
    sponsor = Paragraph(index=first.index, text=first.text,
                        links=list(first.links) + [Link(anchor=l["anchor"], url=l["url"]) for c in client_list[1:] for l in c.links])
    if config.CLIENT_REWRITE:
        clients_mod.attach(sponsor, client_list)

    logger, log_path = new_run_logger()
    logger.info(f"ARTICLE TITLE: {article.title}")
    logger.info(f"SPONSOR PARAGRAPH: {sponsor.text}")
    for c in client_list:
        logger.info(f"[client] {c.id} {c.host}: paragraph {c.paragraph.index}, links "
                    + ", ".join(f'{l["id"]} {l["anchor"]!r}' for l in c.links))
    for note in client_notes:
        logger.info(f"[client] {note}")
    started = time.time()
    title = article.title or Path(req.filename).name or "upload.docx"
    try:
        if config.CLIENT_REWRITE and client_list:
            # what each client sells is read first, so the market guess below does not rest on link addresses alone
            try:
                clients_mod.run_briefs(client_list, "", logger)
            except Exception:
                logger.warning("[client] the early client read failed; the market guess uses the link addresses alone", exc_info=True)
        orient = pipeline.run_orient(article, sponsor, logger, clients=client_list)
        # the claim-backing search is unused by the market-first chain (nothing reads run.claim_pool there)
        claim_future = None if config.CMI_CHAIN_V2 else _start_claim_search(orient, logger)
        candidates = pipeline.run_match_catalog(orient, logger)
        candidates = pipeline.run_tier_catalog(orient, article, candidates, logger)
        own_note = pipeline.own_market_report_note(orient, candidates, logger)
    except (PipelineError, LLMError) as e:
        # no run token exists yet (it is minted below, after the LLM work), but the calls that did
        # happen were paid for, so report them under their own id
        _emit_progress(logger, secrets.token_hex(16), title, "step1", started,
                       doc_title=_doc_title(article, Path(req.filename).name))
        raise _pipeline_failure(logger, "Step 1", e)

    _prune_runs()
    token = secrets.token_hex(16)
    _RUNS[token] = RunState(
        filename=Path(req.filename).name or "upload.docx",
        article=article, sponsor=sponsor, orient=orient,
        candidates=candidates, logger=logger, log_path=log_path, claim_future=claim_future,
        clients=client_list, client_notes=list(client_notes), warnings=[own_note] if own_note else [],
    )
    logger.info(f"STEP 1 DONE — run token {token[:8]}…, {len(candidates)} candidates")
    _persist_run(token, _RUNS[token])
    _emit_progress(logger, token, title, "step1", started, doc_title=_doc_title(article, Path(req.filename).name))
    return {
        "token": token,
        "run_token": token,
        "orient": orient,
        "suggested_markets": orient.get("suggested_markets") or {"tier1": [], "tier2": [], "tier3": []},
        "candidates": [_candidate_dict(c) for c in candidates],
        "own_market": external_reports.own_market(orient),
        "warnings": [own_note] if own_note else [],
        "chain_mode": config.CHAIN_MODE,
        "cmi_match": _candidate_dict(m) if (m := _exact_cmi(orient)) else None,
    }


def _fetch_cmi_sheets(
    chosen: list[reports.CatalogEntry], logger: logging.Logger, page_urls=(), market: str = "",
) -> tuple[list[reports.Report], list[dict]]:
    """Fetch every ticked CMI report (and every pasted CMI page outside the catalog) and read each into a fact sheet, in
    parallel (the order is kept: the first is the primary report)."""
    with ThreadPoolExecutor(max_workers=max(1, len(chosen) + len(page_urls))) as pool:
        fetched = list(pool.map(lambda c: pipeline.run_fetch_confirmed_report(c, logger), chosen))
        fetched += list(pool.map(lambda u: reports.fetch_report_page(u, market, logger), page_urls))
        sheets = list(pool.map(lambda r: facts.run_fact_sheet(r.name, r, logger), fetched))
    return fetched, sheets


def _outside_report(market: str, sheet: dict, texts: dict[str, str]) -> reports.Report:
    """A stand-in Report for an article with no CMI report: the market's own name, no link, and the text of the page the
    headline figures came from."""
    lead_url = next((u for u in texts), "")
    return reports.Report(
        news_id=0, name=market, subject=market, url="", source="outside report",
        sections={"live_report_page": texts.get(lead_url, "")},
        segment_terms=[i for seg in sheet.get("segments") or [] for i in seg["items"]],
    )


def _use_outside_pages(
    market: str, pages: list[tuple[str, str, str]], titles: dict[str, str], warnings: list[str], logger: logging.Logger,
    covered_out: list[str] | None = None,
) -> tuple[dict, list[dict], dict[str, str]]:
    """Read outside report pages `(url, text, market)` into one fact sheet. A page counts when it states a figure for its
    market exactly. When none does, the editor's own choice is respected rather than refused: each page is read again
    for the market its own title names (a report on 'Translation Services' ticked for 'Human Translation Services'), and the
    editor is told in plain words that a related market's figures stand in (those markets are also appended to `covered_out`).
    Returns (sheet, sources, {url: text})."""
    if not pages:
        return {}, [], {}
    sheet, sources, texts = external_reports.build_external_sheet(market, pages, logger)
    if sources:
        for u, _, page_market in pages:
            if u not in texts:
                warnings.append(f"The page {u} did not state figures for {page_market}, so none of it was used.")
        return sheet, sources, texts
    standin = []
    for u, text, page_market in pages:
        own = external_reports.page_market_name(titles.get(u, ""), text)
        if own and own.lower() != page_market.lower():
            standin.append((u, text, own))
    if standin:
        sheet, sources, texts = external_reports.build_external_sheet(market, standin, logger)
        if sources:
            covered = sorted({own for u, _, own in standin if u in texts})
            if covered_out is not None:
                covered_out += covered
            warnings.append(
                f"No page states figures for {market} exactly. The report(s) used cover {', '.join(covered)}, a related "
                f"market, so those figures stand in for {market}. Check that they fit the article.")
            return sheet, sources, texts
    for u, _, page_market in pages:
        warnings.append(f"The page {u} did not state figures for {page_market}, so none of it was used.")
    return {}, [], {}


class ReportUnusable(PipelineError):
    """The ONE report the editor pasted could not be read or gave no usable figure: /reports/fetch answers 422 with the reason."""


def _build_reports(
    run: RunState, chosen: list[reports.CatalogEntry], urls: list[str], markets=(), url_markets=None, cmi_pages=(),
    timer: "StageTimer | None" = None,
) -> dict:
    """The REPORT half of the market-first chain (plan §3 diagram): read the chosen reports into the fact sheet.
    Returns {"report": reports.Report, "fact_sheet", "report_mode", "warnings"}; nothing is stored on the run (the caller does).

    Which reports (R1-R3): when a CMI report was chosen it is the ONLY source — no competitor reports, no pasted
    links, no outside figure pages, no web figure gap-fill; a headline figure the report does not state simply stays
    a gap (the article states no figure for it). Without a CMI report the article links to none: report links the
    editor pasted/ticked (each scoped to the market it was found for) and, when they ticked nothing and pasted
    nothing, what the search finds for the picked market. Every figure that comes from an outside report is moved
    by 3-5% and listed for the editor (variance.py); a non-CMI sheet missing ALL THREE headline figures gets them
    from one web-searched outside page instead, marked external, varied 3-5% and flagged to the editor
    (facts.fill_headline_from_web)."""
    timer = timer or StageTimer(run.logger, "Reports")
    warnings: list[str] = []
    hosts = [search.urlparse(l.url).netloc.lower().removeprefix("www.") for l in run.sponsor.links if l.is_external]
    markets = _clean_markets(markets)      # one market at most, trimmed (R1)
    umarkets = {(k or "").strip(): v for k, v in (url_markets or {}).items() if v}
    cmi_reports: list[reports.Report] = []
    sheets: list[dict] = []
    sources: list[dict] = []
    if chosen or cmi_pages:
        with timer.stage("Fetch CMI reports and fact sheets"):
            cmi_reports, sheets = _fetch_cmi_sheets(
                chosen, run.logger, cmi_pages, markets[0] if markets else external_reports.own_market(run.orient))
        sources = [{"name": r.name, "url": r.url, "kind": "cmi"} for r in cmi_reports]
    market = cmi_reports[0].name if cmi_reports else (markets[0] if markets else external_reports.own_market(run.orient))
    if not market:
        raise PipelineError("The agent could not name this article's market. Pick a matched report and try again.")
    outside_texts: dict[str, str] = {}
    covered: list[str] = []      # related markets whose figures stand in for `market` (see _use_outside_pages)
    # A report the editor chose (a found one or a pasted link) is the ONLY report read: nothing else is searched or
    # substituted for it. Only a market picked with no report chosen may fall back to a web search.
    pasted = bool(urls) and not markets
    chosen_report = bool(urls)
    # R3: with a CMI report chosen, no outside report is read at all — the branch below runs only for a market
    # pick (search finds the market's reports) or pasted links.
    if not cmi_reports:
        with timer.stage("Outside reports"):
            titles = {r.get("url"): r.get("title", "") for r in run.found_reports}
            pages = []
            for u in urls:
                text = external_reports.read_page(u, run.logger)
                if text:
                    pages.append((u, text, umarkets.get(u) or market))
                else:
                    warnings.append(
                        f"The link {u} could not be read (the site shows the agent only a short preview, or blocks it) "
                        "and was skipped.")
            if not urls:
                if markets:
                    pages = []
                    for m in markets:
                        pages += [(u, t, m) for u, t in external_reports.find_pages(m, hosts, run.logger)]
                else:
                    pages = [(u, t, market) for u, t in external_reports.find_pages(market, hosts, run.logger)]
            # The editor chose exactly ONE report: only that report is read. Another report from the found list is never
            # substituted for it (that put a different market's figures under the chosen report).
            ext_sheet, ext_sources, outside_texts = _use_outside_pages(market, pages, titles, warnings, run.logger, covered)
            if ext_sources:
                sheets.append(ext_sheet)
                sources += ext_sources
    if not sheets:
        if pasted:
            raise ReportUnusable(" ".join(
                warnings + ["No figures were taken from this link. Paste another report link, or pick a suggested market "
                            "and let the agent find a report."]))
        if chosen_report:
            raise ReportUnusable(" ".join(
                warnings + ["No figures were taken from the report you chose. Choose another report from the list, "
                            "paste a report link of your own, or build your own fact sheet."]))
        # No usable report anywhere: before giving up, search the web for the market's own size, forecast and
        # CAGR (one outside page, the same strict checks, varied 3-5%). Only when even that finds nothing does
        # the step fail.
        fs = facts._empty_fact_sheet()
        fs.update({"sources": [], "variance": [], "report_mode": "external"})
        with timer.stage("Headline figures from web"):
            filled = facts.fill_headline_from_web(fs, market, hosts, run.logger)
        warnings += filled
        if len(fs["gaps"]) == 3:
            raise PipelineError(" ".join(
                [f"No report could be found for {market}."] + warnings
                + ["Paste a link to a report on this market, or tick another report, and try again."]))
        report = _outside_report(market, fs, {})
        mode = fs["report_mode"]
    else:
        if len(sheets) > 1 or not cmi_reports:
            fs = facts.merge_fact_sheets(sheets, sources)
        else:
            fs = sheets[0]
            fs["sources"], fs["report_mode"], fs["variance"] = sources, "cmi", []
        mode = fs["report_mode"]
        report = cmi_reports[0] if cmi_reports else _outside_report(market, fs, outside_texts)
    if mode != "cmi":
        warnings.insert(0, (
            "A competitor report was used instead of a CMI report. Every figure was adjusted by 3-5% and no report is "
            "linked in the article. Verify all values before proceeding."
            if mode == "external" else
            "Report links you added were used beside the CMI report. Their figures were adjusted by 3-5%. "
            "Verify all values before proceeding."))
        # A non-CMI sheet missing ALL three headline figures gets them from one web-found outside page (marked
        # external and varied); a sheet that already states one of them is never mixed with a second source.
        if len(fs["gaps"]) == 3:
            if pasted:
                warnings.append(
                    "The page states no market size, forecast or growth rate, so none is used. Press Edit to enter them "
                    "yourself, or paste another link.")
            else:
                with timer.stage("Headline figures from web"):
                    filled = facts.fill_headline_from_web(fs, market, hosts, run.logger)
                if len(fs["gaps"]) < 3:
                    warnings.append("The report states no market size, forecast or growth rate, so the agent took them from "
                                    "a web search instead.")
                warnings += filled
    # R3: a CMI report is the only source — no figure gap search, no figure backing. A headline figure the
    # report itself does not state stays a gap (the article states no figure for it). Only the non-CMI web
    # fill above (fill_headline_from_web) may add outside figures.
    warnings += forecast_period.roll_forward(fs, run.logger)
    hosts_used = sorted({external_reports.host_of(s["url"]) for s in fs.get("sources") or [] if s.get("kind") != "cmi" and s.get("url")})
    return {"report": report, "fact_sheet": fs, "report_mode": mode, "warnings": warnings,
            "covers_market": ", ".join(covered) if covered else market, "host": ", ".join(hosts_used)}


def _search_segment_terms(run: RunState, report: reports.Report, fs: dict) -> list[str]:
    """The segment names the market search is planned from: the report's own, unless the editor changed the sheet's segments."""
    if any(g.get("edited_by_editor") for g in fs.get("segments") or []) or any(r["kind"] == "segments" for r in fs.get("editor_removed") or []):
        return [i for g in fs.get("segments") or [] for i in g["items"]]
    return list(report.segment_terms)


def _topic_mode() -> bool:
    return config.CHAIN_MODE == "topics"


def _jsonable(o):
    """Copy of o with every set turned into a sorted list (the evidence items' "sections" set), so it serialises."""
    if isinstance(o, (set, frozenset)):
        return sorted(_jsonable(x) for x in o)
    if isinstance(o, dict):
        return {k: _jsonable(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_jsonable(x) for x in o]
    return o


def _ensure_topics(run: RunState, refresh: bool = False, rival_mode: str | None = None) -> dict:
    """The topic chain's engine output for this run, computed once (or again on refresh)."""
    if run.report is None or run.fact_sheet is None or not run.fact_sheet_confirmed:
        raise HTTPException(400, "Choose first: proceed with the CMI report or without it.")
    if refresh or not run.topic_state.get("result"):
        market = run.picked_markets[0] if run.picked_markets else run.report.name
        offer = str((run.orient or {}).get("client_offer") or "").strip() if isinstance(run.orient, dict) else ""
        context = (f"A blog post in the market of what the client sells: {offer}" if offer
                   else run.article.title + "\n" + run.article.body[:1500])
        cmi_report = run.report if run.report_mode != "external" else None
        try:
            result = topic_engine.run_topics(
                market, context, cmi_report, run.logger, refresh=refresh, rival_mode=rival_mode,
                sheet_exclude_hosts=[search.urlparse(l.url).netloc.lower().removeprefix("www.")
                                     for l in run.sponsor.links if l.is_external])
        except (PipelineError, LLMError, LiveFetchError) as e:
            raise _pipeline_failure(run.logger, "Topics step", e)
        sheet = result.pop("market_sheet", None)
        if sheet is not None and run.report_kind == "none":
            # the no-CMI run's empty placeholder sheet becomes the sheet read from the rival pages (same object as its tab's)
            warnings = sheet.pop("warnings", [])
            run.fact_sheet.clear()
            run.fact_sheet.update(sheet)
            run.report_warnings = list(warnings)
            if run.report_tabs.get("none"):
                run.report_tabs["none"]["warnings"] = list(warnings)
        run.topic_state["result"] = result
        run.topic_state["pick"] = list(result["pick"])
        _reset_topic_downstream(run)
        run.topic_state["confirmed"] = False
    return run.topic_state["result"]


def _reset_topic_downstream(run: RunState) -> None:
    run.hits = None
    run.selection = None
    run.evidence = None
    run.plan_inputs = None
    run.title = ""
    run.sections = []
    run.faq = []
    run.evidence_citations = []
    run.canvas = {}
    for k in ("picked", "hits", "items", "title_basis", "facts_used"):
        run.topic_state.pop(k, None)


def _topics_payload(run: RunState) -> dict:
    result = run.topic_state.get("result")
    if result:
        engines = {p["phrase"]: list(p.get("engines") or []) for p in result.get("phrases") or []
                   if isinstance(p, dict) and p.get("phrase")}

        def _with_engines(items):
            out = []
            for t in items or []:
                if isinstance(t, dict) and "phrase_engines" not in t:
                    t = {**t, "phrase_engines": {ph: engines.get(ph, []) for ph in (t.get("phrases") or [])
                                                 if isinstance(ph, str)}}
                out.append(t)
            return out

        topics = _with_engines(result.get("topics"))
        screened = _with_engines(result.get("screened_out"))
        phrases = sorted(result.get("phrases") or [], key=lambda p: p.get("score") or 0, reverse=True)[:300]
        result = _jsonable({**result, "phrases": phrases, "topics": topics, "screened_out": screened})
    hits = run.topic_state.get("hits") or {}
    return {"chain_mode": config.CHAIN_MODE, "result": result or None, "pick": run.topic_state.get("pick", []),
            "evidence_counts": {tid: len(h) for tid, h in hits.items()},
            "geo_countries": {p["id"]: p["country"] for p in ((run.topic_state.get("geo") or {}).get("parts") or []) if isinstance(p, dict)},
            "confirmed": bool(run.topic_state.get("picked")) or bool(run.topic_state.get("confirmed")),
            "fact_sheet": run.fact_sheet, "fact_sheet_warnings": list(run.report_warnings or []),
            "report_mode": run.report_mode}


def _step2_topics(run: RunState) -> dict:
    run.logger.info("EVIDENCE STEP (topic chain)")
    result = _ensure_topics(run)
    pick = run.topic_state.get("pick") or topic_engine.default_pick(result["topics"])
    by_id = {t["id"]: t for t in result["topics"]}
    picked = [by_id[i] for i in pick if i in by_id]
    if not picked:
        raise HTTPException(400, "Pick at least one topic first.")
    core = result["core"]
    exact = topic_evidence.exact_term(core, external_reports.own_market(run.orient))
    run.logger.info(f"[topic-evidence] search words: core {core!r}, exact {exact!r}")
    timer = run.step2_timer = StageTimer(run.logger, "Evidence")
    warnings: list[str] = list(run.client_notes) + list(run.report_warnings)
    growth = None
    geo = None
    try:
        if run.clients and config.CLIENT_REWRITE:
            with timer.stage("Client check"):
                clients_mod.run_briefs(run.clients, run.report.name, run.logger)
            for c in run.clients:
                warnings += [f"{c.host}: {n}" for n in clients_mod.brief_notes(c)]
        with timer.stage("Growth reasons"):
            growth = topic_evidence.growth_topic(run.fact_sheet, core, run.logger)
        with timer.stage("Country picks"):
            geo = topic_evidence.geo_topic(run.fact_sheet, core, run.logger)
        exclude = tuple(x.lower() for x in clients_mod.host_names(run.clients) + [c.host for c in run.clients])
        with timer.stage("Topic web search"):
            hits_by = topic_evidence.collect(picked, core, run.logger, growth=growth, geo=geo,
                                                scope=run.topic_state["result"].get("scope"), market=run.report.name,
                                                exact=exact, exclude=exclude)
    except (PipelineError, LLMError, LiveFetchError) as e:
        raise _pipeline_failure(run.logger, "Evidence step", e)
    run.topic_state["picked"] = picked
    run.topic_state["tried"] = [t["id"] for t in picked]
    run.topic_state["hits"] = hits_by
    run.topic_state["growth"] = growth
    run.topic_state["geo"] = geo
    run.topic_state.pop("items", None)
    seen: set[str] = set()
    flat = []
    for hs in hits_by.values():
        for h in hs:
            if h.url not in seen:
                seen.add(h.url)
                flat.append(h)
    run.hits = flat
    run.demand = {"questions": []}
    run.publisher = {"points": []}
    for t in picked:
        n = len(hits_by.get(t["id"]) or [])
        if n < 2:
            warnings.append(f"Only {n} search hit(s) found for the topic \"{t.get('topic') or t['id']}\".")
    run.warnings = warnings
    run.timings = timer.summary()
    return {"chain_mode": "topics", "report": _report_dict(run.report), "hits": [_hit_dict(h) for h in run.hits],
            "fact_sheet": run.fact_sheet, "topics": _topics_payload(run), "timings": run.timings, "warnings": run.warnings,
            "clients": _client_dicts(run), "demand": run.demand, "publisher": run.publisher,
            "report_mode": run.report_mode}


def _orient_vocabulary(run: RunState) -> list[str]:
    """Extra market vocabulary for the source-passage anchors: the orient scope keywords and the bare candidate
    market names. Single words that are generic or shorter than 4 letters would match anything and are left out."""
    from topic_gap import sitemaps
    orient = run.orient if isinstance(run.orient, dict) else {}
    raw = [k for k in (orient.get("scope_keywords") or []) if isinstance(k, str)]
    for c in orient.get("candidate_markets") or []:
        if isinstance(c, str):
            c = c.strip()
            raw.append(c[:-7].strip() if c.lower().endswith(" market") else c)
    out = []
    for p in raw:
        p = p.strip()
        words = re.findall(r"[A-Za-z0-9]+", p)
        if not words:
            continue
        if len(words) == 1 and (len(words[0]) < 4 or sitemaps._stem(words[0].lower()) in sitemaps.GENERIC):
            continue
        out.append(p)
    return list(dict.fromkeys(out))


def _backup_topics(run: RunState) -> list[dict]:
    """Backup topics offered when a picked topic finds no facts: not tried yet, no CMI coverage, fewer than 3 rival
    firms cover it fully; most rival coverage (full + partial) first."""
    topics = run.topic_state["result"]["topics"]
    tried = set(run.topic_state.get("tried") or [t["id"] for t in run.topic_state.get("picked") or []])
    kept = []
    for n, t in enumerate(topics):
        cs = t.get("coverage_summary") or {}
        yes = cs.get("rivals_yes") or []
        if t["id"] not in tried and cs.get("cmi") in ("no", "unknown") and len(yes) < 3:
            kept.append((-(len(yes) + len(cs.get("rivals_partial") or [])), n, t))
    kept.sort(key=lambda k: (k[0], k[1]))
    return [{"id": t["id"], "topic": t.get("topic"), "analyst_question": t.get("analyst_question"),
             "rivals_full": len((t.get("coverage_summary") or {}).get("rivals_yes") or []),
             "rivals_partial": len((t.get("coverage_summary") or {}).get("rivals_partial") or [])}
            for _, _, t in kept[:5]]


def _step3_topics(run: RunState, *, new_ids: set[str] | None = None) -> dict:
    """When new_ids is given, facts are selected only for those topics and the earlier facts
    (run.topic_state["items"]) are kept."""
    if not run.topic_state.get("picked"):
        raise HTTPException(400, "run the evidence step first")
    run.logger.info("STEP 3 (topic chain)")
    try:
        all_topics = topic_evidence._topics_with_growth(run.topic_state["picked"], growth=run.topic_state.get("growth"), geo=run.topic_state.get("geo"))
        def _select(topics):
            return topic_evidence.select(topics, run.topic_state["hits"], run.report.name, run.logger,
                                         scope=run.topic_state["result"].get("scope"),
                                         anchors=topic_passages.anchor_terms(run.report.name, run.topic_state["result"].get("scope"),
                                                                             run.fact_sheet,
                                                                             extra=_orient_vocabulary(run)))
        if new_ids is None:
            items = _select(all_topics)
        else:
            fresh = _select([t for t in all_topics if t["id"] in new_ids])
            old = list(run.topic_state.get("items") or [])
            norm = lambda i: " ".join(str(i["text"]).lower().split())
            seen = {norm(i) for i in old}
            merged = old + [f for f in fresh if norm(f) not in seen]
            items = []
            for n, it in enumerate(merged, 1):
                it = dict(it)
                it["id"] = f"E{n}"
                items.append(it)
        have = {i["topic"] for i in items}
        with_facts = [t for t in run.topic_state["picked"] if t["id"] in have]
        write = with_facts[:config.TOPIC_WRITE_COUNT]
        spare = with_facts[config.TOPIC_WRITE_COUNT:]
        if spare:
            run.logger.info(f"[topics] {len(write)} topics with facts are written; spare topics not used: {[t['id'] for t in spare]}")
            keep = {t["id"] for t in write} | {"kp", "why", "geo"}
            items = [dict(i, id=f"E{n}") for n, i in enumerate((i for i in items if i["topic"] in keep), 1)]
            have = {i["topic"] for i in items}
        short = len(write) < config.TOPIC_WRITE_COUNT
        prefix = "No facts that answer the topic were found for "
        run.warnings = [w for w in run.warnings if not w.startswith(prefix)]
        dropped = []
        if short:
            for t in run.topic_state["picked"]:
                if t["id"] not in have:
                    run.warnings.append(f'{prefix}"{t.get("topic") or t["id"]}", so it was left out of the post.')
            dropped = [{"id": t["id"], "topic": t.get("topic") or t["id"]}
                       for t in run.topic_state["picked"] if t["id"] not in have]
        run.topic_state["dropped"] = dropped
        if not any(t["id"] in have for t in run.topic_state["picked"]):
            run.topic_state["picked"] = []
            run.topic_state["items"] = []
            run.plan_inputs = None
            run.longtails = []
            run.selection = {"mode": "topics", "evidence": []}
            run.evidence = ""
            return {"chain_mode": "topics", "selection": run.selection, "evidence": run.evidence,
                    "items_by_topic": {}, "long_tail_keywords": run.longtails, "warnings": run.warnings,
                    "dropped_topics": dropped, "backup_topics": _backup_topics(run)}
        run.topic_state["picked"] = [t for t in run.topic_state["picked"] if t["id"] in have]
        run.plan_inputs = topic_evidence.build_inputs(
            run.report.name, run.fact_sheet, items, clients=run.clients if config.CLIENT_REWRITE else [],
            topics=run.topic_state["picked"])
        run.longtails = [dict(lt) for lt in run.plan_inputs.longtails]
    except (PipelineError, LLMError, LookupError) as e:
        raise _pipeline_failure(run.logger, "Step 3", e)
    run.topic_state["items"] = items
    run.selection = {"mode": "topics", "evidence": [
        {"id": i["id"], "text": i["text"], "source": i["source"], "url": i["url"], "date": i["date"], "topic": i["topic"],
         "passage": i.get("passage", ""), "title": i.get("title", ""), "country": i.get("country")}
        for i in items]}
    run.evidence = "\n".join(f"[{i['id']}] ({i['topic']}) {i['text']} — {i['source']} {i['url']}" for i in items)
    counts: dict[str, int] = {}
    for i in items:
        counts[i["topic"]] = counts.get(i["topic"], 0) + 1
    return {"chain_mode": "topics", "selection": run.selection, "evidence": run.evidence,
            "items_by_topic": counts, "long_tail_keywords": run.longtails, "warnings": run.warnings,
            "dropped_topics": dropped, "backup_topics": _backup_topics(run) if dropped else []}


def _spelling_keep(inp):
    return spelling.keep_words(inp.market_name, *inp.terms, *(lt.get("keyword", "") for lt in inp.longtails),
                               *(k for k, _ in inp.secondary_pool))


def _step4_topics(run: RunState) -> dict:
    if not run.topic_state.get("picked"):
        raise HTTPException(400, "No picked topic has facts. Choose a backup topic in Step 3 first.")
    st = run.topic_state
    if not st.get("picked") or st.get("items") is None or run.plan_inputs is None:
        raise HTTPException(400, "Run the evidence and facts steps for the picked topics first.")
    try:
        w = topic_write.run_write(
            run.report.name, run.report, run.plan_inputs, st["picked"], run.sponsor, run.logger,
            growth=st.get("growth"), article_text=run.article.body)
    except (PipelineError, LLMError) as e:
        raise _pipeline_failure(run.logger, "Step 4", e)
    title, sections, faq = w["title"], w["sections"], w["faq"]
    st["faq_questions"] = [dict(q) for q in faq]
    variety = spelling.detect(" ".join(p.text for p in run.article.paragraphs))
    keep = _spelling_keep(run.plan_inputs)
    sections, faq = spelling.apply(sections, faq, variety, keep)
    run.logger.info(f"[spelling] body and FAQ set to {variety} spelling (the guest article's own)")
    run.title, run.sections, run.faq = title, sections, faq
    st["title_basis"] = w["title_basis"]
    st["facts_used"] = w["facts_used"]
    run.evidence_citations = []
    run.plan = None
    run.canvas = {}
    run.logger.info(f"STEP 4 DONE (topic chain) — draft {title!r} ({len(sections)} sections, {len(faq)} FAQ entries)")
    return {"title": title, "sections": _display_sections(sections, run.sponsor, run.report.url), "faq": faq,
            "clients": _client_dicts(run)}


def _step2_v2(run: RunState) -> dict:
    """The EVIDENCE half of the market-first chain (plan §3 diagram): from the CONFIRMED fact sheet and report on the run
    (run.report, run.fact_sheet; /reports/fetch + /reports/confirm built them — no report is fetched or read here), search
    demand, the publisher points and the LLM's search queries feeding the market web search, in parallel."""
    run.logger.info("EVIDENCE STEP (market-first chain)")
    timer = run.step2_timer = StageTimer(run.logger, "Evidence")
    report, fs, mode = run.report, run.fact_sheet, run.report_mode
    warnings: list[str] = list(run.client_notes) + list(run.report_warnings)
    try:
        gap_pages: list[search.SearchHit] = []
        players = list(fs.get("players") or []) if "agent_players" in fs else (list(reports.key_players(report)) or list(fs.get("players") or []))
        segment_terms = _search_segment_terms(run, report, fs)
        # The section search plan, in code, from the confirmed facts: the two sub-segments are fixed HERE (the planner no longer
        # chooses them), and every section's queries are written from its own targets.
        run.subsegments = ev_sections.choose_subsegments(fs, run.logger)
        run.section_plan = pipeline.section_search_plan(fs, report, players, run.subsegments)
        run.logger.info(f"[sections] sub-segments fixed: {[(s['name'], s['split'], s['basis']) for s in run.subsegments]}")
        prep = ThreadPoolExecutor(max_workers=4, thread_name_prefix="step2-v2")
        try:
            def timed(name: str, fn, *args):
                with timer.stage(name):
                    return fn(*args)

            # Real searches first (a few seconds): they ground the long-tail list and order the secondary-keyword pool.
            keywords_f = prep.submit(timed, "Keyword research", keyword_research.research, report.name, run.logger)

            def real_queries() -> list[str]:
                return [s["query"] for s in keywords_f.result()["suggestions"]]

            clients_f = (prep.submit(timed, "Client check", clients_mod.run_briefs, run.clients, report.name, run.logger)
                         if run.clients and config.CLIENT_REWRITE else None)
            demand_f = publisher_f = None
            if config.EVIDENCE_ONE_CALL:
                # The publisher points, the search demand and the search queries are ONE call (evidence_call.py).
                def prep_call() -> dict:
                    result = evidence_call.run_evidence_prep(
                        run.article, run.sponsor, report.name, fs, players, segment_terms, run.section_plan, real_queries(), run.logger)
                    result["demand"]["keyword_research"] = keywords_f.result()
                    return result

                prepared = prep.submit(timed, "Evidence prep call", prep_call).result()
                demand_result, publisher_result, prepared_queries = prepared["demand"], prepared["publisher"], prepared["queries"]
            else:
                def demand_with_keywords():
                    result = demand.run_search_demand(report.name, fs, run.logger, real_queries=real_queries())
                    result["keyword_research"] = keywords_f.result()
                    return result

                demand_f = prep.submit(timed, "Search demand", demand_with_keywords)
                publisher_f = prep.submit(
                    timed, "Publisher points", publisher.run_publisher_points, run.article, run.sponsor, report.name, run.logger)
                search_queries_f = prep.submit(
                    timed, "Plan market search queries", pipeline.prepare_search_queries, report.name,
                    players, run.logger, segment_terms, run.section_plan,
                )
                prepared_queries = search_queries_f.result()
            run.section_queries = prepared_queries[0] if isinstance(prepared_queries[0], dict) else {}
            run.search_groups = list(prepared_queries[1])
        finally:
            prep.shutdown(wait=False)
        with timer.stage("Market web search"):
            # One search for every section (the U.S. section's queries are part of it) within one Bing budget.
            hits = pipeline.run_search_evidence(
                report.name, run.sponsor, run.candidates, run.logger,
                key_players=players, orient=run.orient, segments=segment_terms,
                search_queries=prepared_queries, subsegments=run.subsegments,
            )
        if demand_f is not None:
            demand_result, publisher_result = demand_f.result(), publisher_f.result()
        if clients_f is not None:
            clients_f.result()
            for c in run.clients:
                warnings += [f"{c.host}: {n}" for n in clients_mod.brief_notes(c)]
    except (PipelineError, LLMError, LiveFetchError) as e:
        raise _pipeline_failure(run.logger, "Evidence step", e)
    # The count the editor should judge is the STRONG one — hits kept by a rule that names the market
    # or its topic vocabulary (search.STRONG_RULES), not just a key player or a trusted host. The raw
    # kept count can look healthy while nearly everything in it is noise (one real run: 47 kept, 46
    # noise), so the response carries strong_hits and warns when even that is thin: the trends may
    # end up built from the report's own drivers alone.
    strong_hits = search.strong_hit_count(hits)
    if strong_hits < 4:
        warnings.append(f"Only {strong_hits} news item(s) about this market were found; the trends may lean on the report's own drivers.")
    run.hits, run.gap_pages, run.demand, run.publisher = hits, gap_pages, demand_result, publisher_result
    run.warnings = warnings
    run.timings = timer.summary()
    section_hits = ev_sections.hit_counts(hits)
    run.logger.info(
        f"EVIDENCE STEP DONE in {run.timings['total_s']}s — report {report.name} ({mode}), {len(hits)} hits ({strong_hits} strong; by section {section_hits}), "
        f"{len(demand_result.get('questions') or [])} MSQ(s), fact sheet gaps: {fs['gaps'] or 'none'}"
    )
    return {
        "report": _report_dict(report), "hits": [_hit_dict(h) for h in hits],
        "fact_sheet": fs,
        "demand": demand_result,
        "publisher": publisher_result,
        "timings": run.timings,
        "report_mode": mode, "warnings": warnings,
        "strong_hits": strong_hits,
        "sections": section_hits,
        "subsegments": run.subsegments,
        "clients": _client_dicts(run),
    }


@app.post("/check_report_url")
def check_report_url(req: CheckReportUrlRequest) -> dict:
    """Early feedback on a report link the editor pasted (Step 1): readable, and about this article's market?"""
    run = _get_run(req.run_token)
    market = (req.market or "").strip() or external_reports.own_market(run.orient) or (run.candidates[0].keyword if run.candidates else "")
    return external_reports.check_url(req.url, market, run.logger, cmi=req.cmi)


class FindReportsRequest(BaseModel):
    run_token: str | None = None
    markets: list[str] = Field(default_factory=list)


def _clean_markets(markets) -> list[str]:
    """The ONE market the editor picked (R1: market names are never plural): the first non-empty
    entry, stripped. Anything after it came from the old multi-market UI and is dropped."""
    for m in markets or []:
        m = (m or "").strip()
        if m:
            return [m]
    return []


@app.post("/step2/find_reports")
def find_reports(req: FindReportsRequest) -> dict:
    """Step 2 pre-pass: what the web search offers for the one market the editor picked, as tickable
    candidates — no page is read or used yet."""
    run = _get_run(req.run_token)
    markets = _clean_markets(req.markets)
    if not markets:
        raise HTTPException(400, "Pick one market.")
    hosts = [search.urlparse(l.url).netloc.lower().removeprefix("www.") for l in run.sponsor.links if l.is_external]
    # Look at a few more than are shown, and offer only the pages the agent can really read (a ticked report that then
    # fails to open is the worst outcome for the editor).
    candidates = external_reports.keep_readable(
        external_reports.find_candidate_pages(markets, hosts, run.logger, per_market=10), run.logger, want=6)
    # remembered on the run so GET /run/{run_token} can rehydrate the picker after a reload
    run.picked_markets = markets
    run.found_reports = candidates
    _persist_run(req.run_token, run)
    return {"markets": markets, "reports": candidates}


# A pasted report link must be a web link with a dotted host (the frontend runs the same check before Fetch).
_WEB_LINK_RE = re.compile(r"^https?://[^\s/]+\.[^\s/]+", re.I)


def _resolve_report_pick(run: RunState, req: ReportsFetchRequest) -> tuple[list[reports.CatalogEntry], list[str], list[str], list[str]]:
    """What one tab's fetch should read: (catalog reports, competitor links, markets, CMI pages outside the catalog).
    kind "cmi" uses only the report ids / CMI link (R1/R2/R3: the first id wins, the link is a CMI pick of its own — a
    catalog report becomes the picked report, any other CMI page is read as a CMI page — and a market or competitor link
    is never mixed in); kind "competitor" uses only the market and the competitor links, which refuse a CMI link outright
    (pasted there, a CMI figure was treated as a competitor's and adjusted)."""
    picked: list[reports.CatalogEntry] = []
    cmi_pages: list[str] = []
    if req.kind == "cmi":
        for rid in list(dict.fromkeys(req.report_ids))[:1]:
            entry = next((c for c in run.candidates if c.news_id == rid), None)
            if entry is None:
                raise HTTPException(400, f"Report {rid} is not one of the matched reports for this run.")
            picked.append(entry)
        cmi_url = (req.cmi_report_url or "").strip()
        if cmi_url and not (_WEB_LINK_RE.match(cmi_url) and config.is_cmi_url(cmi_url)):
            raise HTTPException(400, "The CMI report link must be a page on coherentmarketinsights.com (starting with http:// or https://).")
        if cmi_url:
            entry = reports.match_report_url(cmi_url)
            if picked:
                run.logger.info(f"REPORTS: a CMI report is already chosen, so the pasted CMI link {cmi_url} was ignored")
            elif entry is not None:
                run.logger.info(f"REPORTS: the pasted CMI link {cmi_url} is the catalog report {entry.news_id} {entry.keyword}; used as the picked report")
                picked.append(entry)
            else:
                run.logger.info(f"REPORTS: the pasted CMI link {cmi_url} is not a catalog report; it is read as a CMI page")
                cmi_pages.append(cmi_url)
        if not picked and not cmi_pages:
            raise HTTPException(400, "Pick a CMI report, or paste the link to a CMI report page.")
        return picked, [], [], cmi_pages
    urls = [u.strip() for u in req.report_urls if u and u.strip()]
    for u in urls:
        if not _WEB_LINK_RE.match(u):
            raise HTTPException(400, f"The competitor link {u} is not a web link. It should start with http:// or https://.")
        if config.is_cmi_url(u):
            raise HTTPException(400, f"The link {u} is a CMI report link. Paste it in the CMI report link box, not among the competitor links.")
    # One report only: the editor chose either a found report or one link of their own.
    if len(urls) > 1:
        run.logger.warning(f"REPORTS: {len(urls)} competitor links were sent; only the first ({urls[0]}) is used")
        urls = urls[:1]
    return [], urls, _clean_markets(req.markets), []


def _activate_report(run: RunState, kind: str) -> None:
    """Make `kind`'s tab the one the Evidence step will use. The sheet is unconfirmed again, and any evidence already collected
    for another sheet is dropped (it was searched from different facts)."""
    tab = run.report_tabs[kind]
    run.report_kind, run.report, run.fact_sheet = kind, tab["report"], tab["fact_sheet"]
    run.report_mode, run.report_warnings, run.warnings = tab["report_mode"], list(tab["warnings"]), list(tab["warnings"])
    run.fact_sheet_confirmed = False
    run.hits = run.selection = run.evidence = None
    run.topic_state = {}
    _reset_topic_downstream(run)


def _reports_payload(run: RunState) -> dict:
    tab = run.report_tabs.get(run.report_kind) or {}
    report = {**_report_dict(run.report), "covers_market": tab.get("covers_market", ""), "host": tab.get("host", "")}
    return {"kind": run.report_kind, "report": report, "fact_sheet": run.fact_sheet,
            "report_mode": run.report_mode, "warnings": run.report_warnings, "confirmed": run.fact_sheet_confirmed}


OWN_SHEET_NOTE = (
    "You are building this fact sheet yourself, because no report covers this market. Add the market size, "
    "forecast, growth rate, segments, U.S. facts, drivers and key players you have. Your figures are used exactly as you "
    "enter them, no source is named for them and no report is linked in the article.")


def _start_own_sheet(run: RunState, req: ReportsFetchRequest) -> dict:
    """The competitor tab's "Build my own fact sheet": an empty sheet for the picked market (else the article's own market)
    that the editor fills in through the usual edits (facts.apply_editor_edits). It is never filled from a report on a
    different market. Its figures are the editor's own: written plainly, never varied, never credited to CMI."""
    market = (_clean_markets(req.markets) or [external_reports.own_market(run.orient)])[0]
    if not market:
        raise HTTPException(400, "Pick a market first.")
    fs = facts._empty_fact_sheet()
    fs.update({"sources": [], "variance": [], "report_mode": "external", "built_by_editor": True, "market_name": market})
    run.picked_markets, run.picked_report_ids, run.picked_urls = [market], [], []
    run.report_tabs["competitor"] = {
        "report": _outside_report(market, fs, {}), "fact_sheet": fs, "report_mode": "external",
        "warnings": [OWN_SHEET_NOTE], "covers_market": market, "host": "",
    }
    _activate_report(run, "competitor")
    run.logger.info(f"REPORTS: the editor is building their own fact sheet for {market}")
    return _reports_payload(run)


def _rename_own_market(run: RunState, raw: str) -> None:
    """The market name the editor typed on their own fact sheet: it becomes the run's market everywhere the evidence search,
    the planner and the writer read it (the stand-in report's name, the picked market, the sheet). Ends in 'Market'."""
    name = " ".join(str(raw or "").split()).strip(" .")
    if not name:
        raise HTTPException(400, "Enter the market name.")
    if not re.search(r"\bmarkets?$", name, re.I):
        name += " Market"
    if name == run.fact_sheet.get("market_name"):
        return
    run.logger.info(f"REPORTS: the editor named their own fact sheet's market {name!r} (was {run.fact_sheet.get('market_name')!r})")
    run.fact_sheet["market_name"] = name
    run.report.name = run.report.subject = name       # the tab holds the same Report object
    run.picked_markets = [name]
    tab = run.report_tabs.get(run.report_kind)
    if tab:
        tab["covers_market"] = name


@app.post("/reports/fetch")
@_reports_step("reports")
def reports_fetch(req: ReportsFetchRequest) -> dict:
    """Reports step, one tab's Fetch button: read the chosen report(s) into a fact sheet (_build_reports), keep it under its
    tab (run.report_tabs[kind]) and make it the run's active sheet, unconfirmed. Evidence is NOT searched here."""
    run = _get_run(req.run_token)
    if req.kind == "competitor" and req.own_sheet:
        return _start_own_sheet(run, req)
    picked, urls, markets, cmi_pages = _resolve_report_pick(run, req)
    # record the editor's picks before any work starts, so a page reload mid-fetch can restore them
    run.picked_markets, run.picked_report_ids, run.picked_urls = markets, [c.news_id for c in picked], urls + cmi_pages
    timer = run.step2_timer = StageTimer(run.logger, "Reports")
    try:
        built = _build_reports(run, picked, urls, markets=markets, url_markets=req.url_markets or {}, cmi_pages=cmi_pages, timer=timer)
    except ReportUnusable as e:
        run.logger.warning(f"REPORTS: the chosen report could not be used: {e}")
        raise HTTPException(422, str(e))
    except (PipelineError, LLMError, LiveFetchError) as e:
        raise _pipeline_failure(run.logger, "Reports step", e)
    timer.summary()
    run.report_tabs[req.kind] = built
    _activate_report(run, req.kind)
    fs = run.fact_sheet
    run.logger.info(f"REPORTS DONE ({req.kind}) — report {run.report.name} ({run.report_mode}), fact sheet gaps: {fs['gaps'] or 'none'}")
    return _reports_payload(run)


class CompetitorChoiceRequest(BaseModel):
    """POST /reports/competitor_choice: what the Competitor screen currently holds, so a tab switch or reload restores it.
    It is one or the other: a suggested market (with the found report picked, if any) or one pasted link."""
    run_token: str | None = None
    market: str = ""
    found_url: str = ""
    link: str = ""


class CmiChoiceRequest(BaseModel):
    """POST /reports/cmi_choice: what the CMI screen currently holds (a picked report or a pasted CMI link, never both)."""
    run_token: str | None = None
    report_id: int | None = None
    cmi_report_url: str = ""


@app.post("/reports/cmi_choice")
def reports_cmi_choice(req: CmiChoiceRequest) -> dict:
    run = _get_run(req.run_token)
    link = (req.cmi_report_url or "").strip()
    run.cmi_choice = {"report_id": None if link else req.report_id, "cmi_report_url": link}
    _persist_run(req.run_token, run)
    return run.cmi_choice


@app.post("/reports/competitor_choice")
def reports_competitor_choice(req: CompetitorChoiceRequest) -> dict:
    run = _get_run(req.run_token)
    link = (req.link or "").strip()
    market = "" if link else (req.market or "").strip()
    run.competitor_choice = {"market": market, "found_url": "" if link else (req.found_url or "").strip(), "link": link}
    _persist_run(req.run_token, run)
    return run.competitor_choice


@app.post("/reports/confirm")
def reports_confirm(req: ReportsConfirmRequest) -> dict:
    """Reports step, Continue: apply the editor's edits to the active fact sheet (facts.apply_editor_edits — used exactly as
    entered, never varied) and mark it confirmed, which is what lets the Evidence step run. `kind` picks the tab to confirm
    when it is not the one fetched last."""
    run = _get_run(req.run_token)
    if req.kind and req.kind != run.report_kind:
        if req.kind not in run.report_tabs:
            raise HTTPException(400, f"No {req.kind} fact sheet has been fetched yet.")
        _activate_report(run, req.kind)
    if run.fact_sheet is None or run.report is None:
        raise HTTPException(400, "No fact sheet yet — fetch a report first.")
    if req.fact_sheet_edits and run.fact_sheet.get("built_by_editor") and "market_name" in req.fact_sheet_edits:
        _rename_own_market(run, req.fact_sheet_edits["market_name"])
    if req.fact_sheet_edits:
        facts.apply_editor_edits(run.fact_sheet, req.fact_sheet_edits)
        run.logger.info(f"REPORTS: the editor edited the {run.report_kind} fact sheet; gaps now {run.fact_sheet['gaps'] or 'none'}")
        # the later steps (the SELECT prompt's category list, the long-tail generator) read the report's own segment names, which an
        # own sheet starts without and an edited one has changed: they follow the sheet, as the market search already does
        run.report.segment_terms = _search_segment_terms(run, run.report, run.fact_sheet)
    if run.fact_sheet.get("built_by_editor") and not facts.flatten_fact_sheet(run.fact_sheet):
        raise HTTPException(400, "Your fact sheet is still empty. Press Edit and add at least one figure or fact.")
    run.fact_sheet_confirmed = True
    run.hits = run.selection = run.evidence = None      # anything searched from the earlier facts is stale
    _persist_run(req.run_token, run)
    return _reports_payload(run)


@app.get("/step2/progress")
def step2_progress(run_token: str | None = None) -> dict:
    """The stages of the running Reports fetch or Evidence step (the page lists them while it waits)."""
    run = _get_run(run_token)
    return run.step2_timer.progress() if run.step2_timer else {"active": [], "done": []}


class TopicsRequest(BaseModel):
    run_token: str | None = None
    refresh: bool = False
    rival_mode: str | None = None


class TopicChoiceRequest(BaseModel):
    run_token: str | None = None
    topic_ids: list[str]


class TopicReplaceRequest(BaseModel):
    run_token: str | None = None
    topic_ids: list[str]


@app.post("/topics")
@_reports_step("topics", quiet_if_free=True)
def topics(req: TopicsRequest) -> dict:
    run = _get_run(req.run_token)
    _ensure_topics(run, refresh=req.refresh, rival_mode=req.rival_mode)
    return _topics_payload(run)


class TopicsCmiRequest(BaseModel):
    """POST /topics/cmi: proceed with one of the suggested CMI reports (`report_id`, else the exact match), or without a
    CMI report (then `market` names the market to search; empty = the agent's own market name). `report_url` is a pasted
    CMI report link; it wins over `report_id`."""
    run_token: str | None = None
    use_cmi: bool
    report_id: int | None = None
    report_url: str = ""   # a pasted CMI report link; it wins over report_id
    market: str = ""


@app.post("/topics/cmi")
@_reports_step("reports")
def topics_cmi(req: TopicsCmiRequest) -> dict:
    """Topic chain's report choice. With the CMI report: read the exact-match catalog report into the fact sheet. Without:
    an empty sheet and a stand-in report for the market, no link and no CMI figures. Either way the sheet counts as
    confirmed and any earlier topics are dropped."""
    run = _get_run(req.run_token)
    if req.use_cmi:
        url = (req.report_url or "").strip()
        if url:
            if not (_WEB_LINK_RE.match(url) and config.is_cmi_url(url)):
                raise HTTPException(400, "The CMI report link must be a page on coherentmarketinsights.com (starting with http:// or https://).")
            entry = reports.match_report_url(url)
            if entry is not None:
                chosen, pages = [entry], []
                run.logger.info(f"TOPICS: the pasted CMI link {url} is the catalog report {entry.news_id} {entry.keyword}")
            else:
                chosen, pages = [], [url]
                run.logger.info(f"TOPICS: the pasted CMI link {url} is not a catalog report; it is read as a CMI page")
        else:
            if req.report_id is not None:
                entry = next((c for c in run.candidates if c.news_id == req.report_id), None)
                exact = _exact_cmi(run.orient)
                if entry is None and exact is not None and exact.news_id == req.report_id:
                    entry = exact
                if entry is None:
                    raise HTTPException(400, f"Report {req.report_id} is not one of the suggested CMI reports for this run.")
            else:
                entry = _exact_cmi(run.orient)
                if entry is None:
                    raise HTTPException(400, "Pick one of the suggested CMI reports, or proceed without a CMI report.")
            chosen, pages = [entry], []
        timer = run.step2_timer = StageTimer(run.logger, "Reports")
        try:
            built = _build_reports(run, chosen, [], cmi_pages=pages, timer=timer)
        except ReportUnusable as e:
            raise HTTPException(422, str(e))
        except (PipelineError, LLMError, LiveFetchError) as e:
            raise _pipeline_failure(run.logger, "CMI report", e)
        timer.summary()
        # the post takes only the market figures, a few drivers and the key players from the report
        market_sheet.reduce_sheet(built["fact_sheet"])
        kind = "cmi"
        if chosen:
            market, run.picked_report_ids = chosen[0].keyword, [chosen[0].news_id]
        else:
            market, run.picked_report_ids = built["report"].name, []
    else:
        market = " ".join(str(req.market or "").split()).strip(" .") or external_reports.own_market(run.orient)
        if not market:
            raise HTTPException(400, "Enter the market name.")
        if not re.search(r"\bmarkets?$", market, re.I):
            market += " Market"
        fs = facts._empty_fact_sheet()
        fs.update({"sources": [], "variance": [], "report_mode": "external", "market_name": market})
        built = {"report": _outside_report(market, fs, {}), "fact_sheet": fs, "report_mode": "external",
                 "warnings": [], "covers_market": market, "host": ""}
        kind, run.picked_report_ids = "none", []
    run.picked_markets, run.picked_urls = [market], []
    run.report_tabs[kind] = built
    _activate_report(run, kind)
    run.fact_sheet_confirmed = True
    run.topic_state = {}
    _reset_topic_downstream(run)
    run.logger.info(f"TOPICS: proceeding {'with the CMI report ' + market if kind == 'cmi' else 'without a CMI report for ' + market}")
    return {"cmi_decision": kind, "market": market, "report": _report_dict(run.report), "report_mode": run.report_mode}


class MarketCheckRequest(BaseModel):
    run_token: str | None = None
    market: str = ""


@app.on_event("startup")
def _build_market_vectors() -> None:
    """Build or load the market-name vectors in the background so typed-name suggestions work by meaning."""
    if config.MARKET_CHECK:
        import market_check
        market_check.start_vectors_build(log)
    try:  # newly published CMI reports are added to the catalog while the user works
        import catalog_sync
        catalog_sync.start_background_sync(log)
    except Exception:
        log.warning("catalog sync could not start", exc_info=True)


@app.post("/market/check")
def market_check_endpoint(req: MarketCheckRequest) -> dict:
    """Is this market name one research firms really publish? Fast (cached sitemap index); never raises."""
    market = " ".join(str(req.market or "").split()).strip(" .")
    if market and not re.search(r"\bmarkets?$", market, re.I):
        market += " Market"
    out: dict = {"market": market, "firms": 0, "real": None, "suggestions": []}
    if not market:
        return out
    try:
        import market_check
        if not market_check._get_index(log):
            return out
        res = market_check.check_name(market, log)
        firms = len(set(res.get("firms") or []) | set(res.get("near_firms") or []))
        out["firms"], out["real"] = firms, firms >= 2
        if out["real"]:
            return out
        core = re.sub(r"\bmarkets?$", "", market, flags=re.I).strip()
        meaning = market_check.meaning_names(core, limit=6)
        if meaning is not None:
            out["suggestions"] = [{"name": r["name"], "firms": r["firms"]} for r in meaning
                                  if r["name"].lower() != market.lower()][:5]
            return out
        from topic_gap import sitemaps
        quals = (r"u\.s\.a?\.?|united states(?: of america)?|north america|latin america|middle east|asia[ -]pacific|"
                 r"apac|emea|global|worldwide|international|europe|asia|us|usa|uk|india|china|japan|canada")
        bare = re.sub(rf"(?<![a-z0-9])(?:{quals})(?![a-z0-9])", " ", core, flags=re.I)
        content = {t for t in re.findall(r"[a-z0-9]+", bare.lower()) if not t.isdigit()}
        full = {t for t in re.findall(r"[a-z0-9]+", core.lower()) if not t.isdigit()}
        generic_words = {"software", "services", "service", "solutions", "solution", "market", "online", "platform",
                         "platforms", "systems", "system", "tools", "tool"}
        words = {t for t in content if sitemaps._stem(t) not in sitemaps.GENERIC and t not in generic_words} or full
        run = _RUNS.get(req.run_token) if req.run_token else None
        orient = (run.orient if run is not None else None) or {}
        extra = str(orient.get("client_offer") or orient.get("topic_summary") or "").strip()
        query = f"{core} {extra}".strip()
        rel = market_check.related_names(words, min_firms=2, limit=10, query=query, logger=log)
        log.info(f"[market-check] {market!r} words={sorted(words)} scores={[(r['name'], r.get('score')) for r in rel]}")
        own = market.lower()
        if any(r.get("score") for r in rel):
            rel = [r for r in rel if r.get("score", 0) >= 0.6]
        out["suggestions"] = [{"name": r["name"], "firms": r["firms"]} for r in rel
                              if r["name"].lower() != own][:5]
    except Exception as e:  # noqa: BLE001 - advisory only
        log.warning(f"[market-check] endpoint failed for {market!r}: {e}")
        out.update({"firms": 0, "real": None, "suggestions": []})
    return out


@app.post("/topics/choice")
def topics_choice(req: TopicChoiceRequest) -> dict:
    run = _get_run(req.run_token)
    result = run.topic_state.get("result")
    if not result:
        raise HTTPException(400, "Run the topics step first.")
    valid = {t["id"] for t in result["topics"]}
    ids = list(dict.fromkeys(req.topic_ids))
    bad = [i for i in ids if i not in valid]
    if bad:
        raise HTTPException(400, f"Not a topic of this run (or screened out): {', '.join(bad)}.")
    if not 1 <= len(ids) <= config.TOPIC_PICK_MAX:
        raise HTTPException(400, f"Pick between 1 and {config.TOPIC_PICK_MAX} topics.")
    run.topic_state["pick"] = ids
    _reset_topic_downstream(run)
    run.topic_state["confirmed"] = True
    _persist_run(req.run_token, run)
    return _topics_payload(run)


@app.post("/topics/replace")
@_reports_step("step3")
def topics_replace(req: TopicReplaceRequest) -> dict:
    """Search backup topics offered after a picked topic found no facts, then rerun Step 3 on the new picked list."""
    run = _get_run(req.run_token)
    if not run.topic_state.get("result") or run.topic_state.get("hits") is None:
        raise HTTPException(400, "Run the evidence step first.")
    ids = list(dict.fromkeys(req.topic_ids))
    valid = {b["id"] for b in _backup_topics(run)}
    if not 1 <= len(ids) <= 5 or any(i not in valid for i in ids):
        raise HTTPException(400, "Pick 1 to 5 of the offered backup topics.")
    need = config.TOPIC_WRITE_COUNT - len(run.topic_state.get("picked") or [])
    if need <= 0:
        raise HTTPException(400, f"The post already has {config.TOPIC_WRITE_COUNT} topics with facts.")
    result = run.topic_state["result"]
    new = [t for t in result["topics"] if t["id"] in ids]
    run.logger.info(f"BACKUP TOPICS: searching {ids}")
    exact = topic_evidence.exact_term(result["core"], external_reports.own_market(run.orient))
    try:
        exclude = tuple(x.lower() for x in clients_mod.host_names(run.clients) + [c.host for c in run.clients])
        hits = topic_evidence.collect(new, result["core"], run.logger,
                                      growth=run.topic_state.get("growth"), scope=result.get("scope"),
                                      market=run.report.name, exact=exact, exclude=exclude)
    except (PipelineError, LLMError, LiveFetchError) as e:
        raise _pipeline_failure(run.logger, "Backup topic search", e)
    run.topic_state["hits"].update(hits)
    run.topic_state["tried"] = list(run.topic_state.get("tried") or []) + ids
    picked = list(run.topic_state.get("picked") or []) + new
    run.topic_state["picked"] = picked
    run.topic_state["pick"] = [t["id"] for t in picked]
    flat = list(run.hits or [])
    seen = {h.url for h in flat}
    for hs in hits.values():
        for h in hs:
            if h.url not in seen:
                seen.add(h.url)
                flat.append(h)
    run.hits = flat
    out = _step3_topics(run, new_ids=set(ids))
    _persist_run(req.run_token, run)
    return out


@app.post("/evidence")
@app.post("/step2")
@_reports_step("step2")
def step2(req: Step2Request) -> dict:
    """Evidence step (was Step 2; the URL stays for compatibility, /evidence is its new name): search the market, demand and
    publisher evidence driven by the CONFIRMED fact sheet on the run. Refuses without one, and never re-fetches a report."""
    run = _get_run(req.run_token)
    run.step2_timer = None      # a retry must not show the failed attempt's stages
    if _topic_mode():
        return _step2_topics(run)
    if config.CMI_CHAIN_V2:
        if run.report is None or run.fact_sheet is None or not run.fact_sheet_confirmed:
            raise HTTPException(400, "Confirm the fact sheet first — finish the Reports step.")
        return _step2_v2(run)
    chosen = next((c for c in run.candidates if c.news_id in run.picked_report_ids), None)
    if chosen is None:
        raise HTTPException(400, "No report selected — confirm a market first.")
    # Market-first chain (docs/restructure_plan.md §3): fact sheet (+ figure gap backing), search demand
    # and publisher points replace the old Step 2 prep (subheading questions, report claims, longtails —
    # those keep running unchanged behind the flag off, see _step2_v2's docstring).
    timer = StageTimer(run.logger, "Step 2")
    try:
        with timer.stage("Fetch CMI report"):
            report = pipeline.run_fetch_confirmed_report(chosen, run.logger)
        # The claim-backing search has been running since Step 1 (see RunState.claim_future); start it now only if it
        # never started (a run restored without it).
        if run.claim_future is None:
            run.claim_future = _start_claim_search(run.orient, run.logger)
        # The three prep steps below used to run strictly one after another, starting each one's
        # evidence search as it finished — which serialized three LLM calls (~30-50s of wall time).
        # None of them needs another's output, so they now run in parallel; each evidence search
        # still starts only once its own prep has produced the thing it searches for, and the web
        # search consumes the pre-generated queries (search_queries=), so the whole chain keeps its
        # original data dependencies. DeepSeek handles concurrent calls; no shared rate gate exists
        # in llm.py, so the parallel calls genuinely overlap.
        prep = ThreadPoolExecutor(max_workers=4, thread_name_prefix="step2-prep")
        try:
            def timed(name: str, fn, *args):
                with timer.stage(name):
                    return fn(*args)

            questions_f = prep.submit(timed, "Draft subheading questions", _harvest_and_select_questions, report.name, run.orient, report, run.logger)
            report_claims_f = prep.submit(timed, "Extract report claims", _extract_report_claims, report.name, report, run.logger)
            search_queries_f = prep.submit(
                timed, "Plan market search queries", pipeline.prepare_search_queries, report.name,
                list(reports.key_players(report)), run.logger, list(report.segment_terms),
            )
            # Long-tail keyword candidates are generated on their own thread in this same parallel prep, from the
            # confirmed report's segments/companies and the article's subject (pipeline.resolve_longtails); nothing
            # below waits on them until the writer, so they cost no extra wall time.
            longtails_f = prep.submit(
                timed, "Generate long-tail keywords", _extract_longtails, report.name, report, run.orient, run.logger,
            )
            # Subheading questions are harvested AND picked before the evidence search below starts, so the
            # evidence search for them can run concurrently with it rather than only after the questions are known.
            run.longtails = longtails_f.result()
            run.questions = questions_f.result()
            question_future = _start_question_evidence_search(run.questions.get("subheading_questions") or [], run.logger, timer)
            # Report claims are extracted the same way and at the same point as subheading questions — the
            # report's own text is only available now, and fixing the claims before the market search starts
            # lets their evidence search run concurrently with it instead of only after.
            run.report_claims = report_claims_f.result()
            report_claim_future = _start_report_claim_evidence_search(run.report_claims, run.logger, timer)
            prepared_queries = search_queries_f.result()
        finally:
            prep.shutdown(wait=False)
        with timer.stage("Market web search"):
            hits = pipeline.run_search_evidence(
                report.name, run.sponsor, run.candidates, run.logger,
                key_players=reports.key_players(report), orient=run.orient, segments=report.segment_terms,
                search_queries=prepared_queries,
            )
        run.claim_pool = run.claim_future.result() if run.claim_future is not None else {}
        run.question_evidence = question_future.result()
        run.report_claim_evidence = report_claim_future.result()
    except (PipelineError, LLMError, LiveFetchError) as e:
        raise _pipeline_failure(run.logger, "Step 2", e)
    run.report, run.hits = report, hits
    run.timings = timer.summary()
    run.logger.info(
        f"STEP 2 DONE in {run.timings['total_s']}s — report {report.news_id} {report.name}, {len(hits)} hits, "
        f"{len(run.questions.get('subheading_questions') or [])} subheading question(s) chosen, "
        f"{len(run.report_claims)} report claim(s) extracted"
    )
    return {
        "report": _report_dict(report), "hits": [_hit_dict(h) for h in hits],
        "claim_hits": _claim_hits_dict(run.claim_pool),
        "questions": run.questions,
        "report_claims": run.report_claims,
        "long_tail_keywords": run.longtails,
        "timings": run.timings,
    }


def _step3_v2(run: RunState) -> dict:
    """Step 3 on the market-first chain (plan §3 diagram): SELECT vets the market news with no
    question/claim backing (those chains are disconnected behind the old flag), and afterwards code
    marks every MSQ answerable / unanswerable and assembles the planner's world (`run.plan_inputs`).
    The same post-processing the devtools build_chain.load_chain applies to its fixtures."""
    run.logger.info("STEP 3 (market-first chain)")
    try:
        fs = run.fact_sheet
        selection, hits, section_counts, thin_warnings = pipeline.run_sectioned_select(
            run.article, run.orient, run.sponsor, run.report, run.hits, run.logger,
            subsegments=run.subsegments, topic_terms=(run.orient or {}).get("topic_terms") or [],
            headline_figures=pipeline._headline_figures(fs))
        run.hits = hits       # the same hits the search returned, so every W(n) still maps to hits[n - 1]
        evidence = pipeline.run_build_evidence(selection, run.hits, run.logger, orient=run.orient)
        evidence_items = [it for it in pipeline._parse_evidence(evidence) if it.get("group") != "article"]
        questions = demand.mark_answerability(
            [dict(q) for q in (run.demand or {}).get("questions") or []],
            run.fact_sheet, evidence_items, run.logger)
        run.demand = {**(run.demand or {}), "questions": questions}
        run.plan_inputs = planning.build_inputs(
            run.report.name, run.fact_sheet, evidence_items, run.demand, run.publisher,
            clients_mod.paragraph_words(run.clients) if run.clients and config.CLIENT_REWRITE else pipeline._word_count(run.sponsor.text),
            clients=run.clients if config.CLIENT_REWRITE else (), subsegments=run.subsegments, sectioned=True)
        # The market-first chain's long-tail phrases come from Step 2's search demand (run.demand's
        # long_tail records), and the planner shards them onto sections via plan_inputs; expose the
        # same list as run.longtails (the old chain sets it in Step 2) so finalize's usage check, the
        # keyword-highlighting pass and the UI all see the phrases the writer was actually told to use.
        run.longtails = [dict(lt) for lt in run.plan_inputs.longtails]
    except (PipelineError, LLMError, LookupError) as e:
        raise _pipeline_failure(run.logger, "Step 3", e)
    run.selection, run.evidence = selection, evidence
    run.warnings = [w for w in run.warnings if not w.startswith("Thin evidence for")] + thin_warnings
    msqs = run.demand.get("questions") if run.demand else []
    run.logger.info(
        f"STEP 3 DONE — {len(selection.get('evidence') or [])} evidence item(s) by section {section_counts}, "
        f"{sum(1 for q in msqs or [] if q.get('answerable'))}/{len(msqs or [])} MSQ(s) answerable")
    # long_tail_keywords rides along for the UI (renderStep3Panel reads state.run.longtails);
    # the old chain's Step 2 response already sent it, this chain populates run.longtails here.
    return {"selection": selection, "evidence": evidence, "demand": run.demand,
            "long_tail_keywords": run.longtails, "sections": section_counts, "subsegments": run.subsegments,
            "minimums": {k: ev_sections.minimum(k) for k in section_counts}, "warnings": thin_warnings,
            "hits": [_hit_dict(h) for h in run.hits]}


@app.post("/step3")
@_reports_step("step3")
def step3(req: Step3Request) -> dict:
    """Step 3: fetch market report facts. Call 2 (LLM) selects usable evidence from the Step 2
    web hits, scoped to the confirmed report."""
    run = _get_run(req.run_token)
    if run.report is None or run.hits is None:
        raise HTTPException(400, "No confirmed report/evidence yet — finish Step 2 first.")
    if _topic_mode():
        return _step3_topics(run)
    if config.CMI_CHAIN_V2:
        return _step3_v2(run)
    # The subheading questions and report claims were already chosen/extracted in Step 2 (see
    # run.questions, run.report_claims); SELECT here only judges which of the evidence gathered for
    # them (run.question_evidence, run.report_claim_evidence) is usable.
    subheading_questions = (run.questions or {}).get("subheading_questions") or []
    try:
        selection = pipeline.run_select(
            run.article, run.orient, run.sponsor, run.report, run.hits, run.logger,
            claim_hits=run.claim_pool, questions=subheading_questions, question_hits=run.question_evidence,
            report_claims=run.report_claims, report_claim_hits=run.report_claim_evidence,
        )
        evidence = pipeline.run_build_evidence(selection, run.hits, run.logger, orient=run.orient, questions=subheading_questions)
    except (PipelineError, LLMError, LookupError) as e:
        raise _pipeline_failure(run.logger, "Step 3", e)
    run.selection, run.evidence = selection, evidence
    run.logger.info(f"STEP 3 DONE — {len(selection.get('evidence') or [])} evidence item(s) selected, "
                     f"{len(selection.get('question_backing') or [])} question backing item(s), "
                     f"{len(selection.get('report_claim_backing') or [])} report claim backing item(s)")
    return {"selection": selection, "evidence": evidence, "questions": run.questions}


def _step4_chain(run: RunState) -> dict:
    """Step 4 on the market-first chain (plan §3 diagram): PLAN (one LLM call, validated and repaired in
    code) ──> WRITE ──> FAQ ANSWERS. Every regeneration runs the full plan call again — there is no
    quality retry anywhere in the chain, so a new draft is a new plan."""
    try:
        plan = planning.run_plan(run.plan_inputs, run.logger)
        run.plan = plan
        _, title, sections, evidence_citations = writer.run_write_v2(
            plan, run.plan_inputs, run.sponsor, run.report, run.logger)
        faq = faqs.run_faq(plan, run.plan_inputs, sections, run.logger)
    except (PipelineError, LLMError) as e:
        raise _pipeline_failure(run.logger, "Step 4", e)
    # one spelling variety for the body and the FAQ: the guest article's own (the evidence and the FAQ step write the other one)
    variety = spelling.detect(" ".join(p.text for p in run.article.paragraphs))
    inp = run.plan_inputs
    keep = spelling.keep_words(inp.market_name, *inp.terms, *(lt.get("keyword", "") for lt in inp.longtails),
                               *(k for k, _ in inp.secondary_pool), json.dumps(plan))
    sections, faq = spelling.apply(sections, faq, variety, keep)
    run.logger.info(f"[spelling] body and FAQ set to {variety} spelling (the guest article's own)")
    run.title, run.sections, run.evidence_citations, run.faq = title, sections, evidence_citations, faq
    run.canvas = {}     # a regenerated draft starts without the previous draft's canvas edits
    run.logger.info(f"STEP 4 DONE — draft {title!r} ({len(sections)} sections, {len(faq)} MSQ FAQ entries"
                    + (f"; plan repairs: {'; '.join(plan.get('repairs'))}" if plan.get("repairs") else "") + ")")
    return {"title": title, "sections": _display_sections(sections, run.sponsor, run.report.url), "faq": faq,
            "clients": _client_dicts(run)}


@app.post("/step4")
@_reports_step("step4")
def step4(req: Step4Request) -> dict:
    """Step 4: write the report (Call 3), then run the SEO/readability revision pass (Call 4)."""
    run = _get_run(req.run_token)
    if run.report is None or run.selection is None or run.evidence is None:
        raise HTTPException(400, "No confirmed report/evidence yet — finish Step 3 first.")
    if _topic_mode():
        return _step4_topics(run)
    if config.CMI_CHAIN_V2:
        return _step4_chain(run)
    try:
        _, title, sections, evidence_citations = pipeline.run_write(
            run.article, run.orient, run.sponsor, run.report, run.evidence, run.logger, longtails=run.longtails
        )
        title, sections, evidence_citations = pipeline.run_revise(
            title, sections, evidence_citations, run.report, run.logger, run.evidence, run.sponsor.text,
            longtails=run.longtails,
        )
        faq = pipeline.run_faq(run.report.name, run.report, title, sections, run.logger, sponsor_text=run.sponsor.text)
    except (PipelineError, LLMError) as e:
        raise _pipeline_failure(run.logger, "Step 4", e)
    run.title, run.sections, run.evidence_citations, run.faq = title, sections, evidence_citations, faq
    run.canvas = {}     # a regenerated draft starts without the previous draft's canvas edits
    run.logger.info(f"STEP 4 DONE — draft '{title}' ({len(sections)} sections, {len(evidence_citations)} evidence citations, {len(faq)} FAQ entries)")
    return {"title": title, "sections": _display_sections(sections, run.sponsor, run.report.url), "faq": faq}


@app.get("/run/{run_token}")
def get_run(run_token: str) -> dict:
    """Full snapshot of a run, for the frontend to rehydrate itself after a page reload.

    Returns everything a fresh client needs to rebuild ``state`` without re-running any
    pipeline step: the article, the confirmed sponsor paragraph, and whichever of
    orient/select/write has completed so far.
    """
    run = _get_run(run_token)
    return {
        "run_token": run_token,
        "filename": run.filename,
        "article": _article_dict(run.article),
        "sponsor_index": run.sponsor.index,
        "sponsor_indexes": [c.paragraph.index for c in run.clients] or [run.sponsor.index],
        "clients": _client_dicts(run),
        "orient": run.orient,
        "own_market": external_reports.own_market(run.orient),
        "candidates": [_candidate_dict(c) for c in run.candidates],
        "hits": [_hit_dict(h) for h in run.hits] if run.hits is not None else [],
        "claim_hits": _claim_hits_dict(run.claim_pool),
        "report": _report_dict(run.report) if run.report else None,
        "selection": run.selection,
        # the Evidence step's section layer (the "sections" key below is the draft's): the two fixed sub-segments, the hits found
        # per section and the selected items per section with their minimums
        "subsegments": run.subsegments,
        "evidence_sections": {
            "hits": ev_sections.hit_counts(run.hits or []),
            "selected": (ev_sections.counts((run.selection or {}).get("evidence") or [], run.subsegments)
                         if run.selection and run.selection.get("mode") != "topics" else {}),
        },
        "questions": run.questions,
        "demand": run.demand,
        "fact_sheet": run.fact_sheet,
        "evidence_done": run.hits is not None,      # the Evidence step has run (hits may still be empty)
        "fact_sheet_confirmed": run.fact_sheet_confirmed,
        "report_kind": run.report_kind,
        "report_tabs": {k: {"report": {"news_id": t["report"].news_id, "name": t["report"].name, "url": t["report"].url,
                                       "covers_market": t.get("covers_market", ""), "host": t.get("host", "")},
                            "fact_sheet": t["fact_sheet"], "report_mode": t["report_mode"], "warnings": t["warnings"]}
                        for k, t in run.report_tabs.items()},
        "publisher": run.publisher,
        "plan": run.plan,
        "long_tail_keywords": run.longtails,
        "timings": run.timings,
        "title": run.title,
        "sections": (
            _display_sections(run.sections, run.sponsor, run.report.url if run.report else None)
            if run.sections else []
        ),
        "faq": run.faq,
        # Step 1 -> Step 2 hand-off: report mode, warnings and the editor's own picks, so a reload
        # during the competitor-report picker (or before confirm) restores the browser's state.
        "report_mode": run.report_mode,
        "warnings": run.warnings,
        "found_reports": run.found_reports,
        "picked_markets": run.picked_markets,
        "picked_report_ids": run.picked_report_ids,
        "picked_urls": run.picked_urls,
        "cmi_choice": run.cmi_choice,
        "competitor_choice": run.competitor_choice,
        "sources": (run.fact_sheet or {}).get("sources", []),
        "chain_mode": config.CHAIN_MODE,
        "cmi_match": _candidate_dict(m) if (m := _exact_cmi(run.orient)) else None,
        "cmi_decision": run.report_kind if run.fact_sheet_confirmed and run.report_kind in ("cmi", "none") else "",
        "topics": _topics_payload(run),
        "topic_items": _jsonable(run.topic_state.get("items") or []),
    }


def _keyword_view(run: RunState, report: reports.Report, sponsor: Paragraph, title: str, sections: list[dict]) -> dict:
    """The keyword side of a draft's display: its sections with the keyword spans marked, the keyword lists
    and the use counts the highlighting itself found. Shared by the final screen and the recheck of a
    humanized draft, so the two can never count a keyword differently."""
    primary_kw, secondary_plan = pipeline._seo_keyword_plan(report.name)
    topic_secondary: list[tuple[str, str]] = []
    if _topic_mode() and run.topic_state.get("picked"):
        # the snapshot keeps the report keywords; each topic section has its own searched phrase as its secondary keyword
        secondary_plan = [(kw, sec) for kw, sec in secondary_plan if sec == "report_context"]
        topic_secondary = list(run.plan_inputs.secondary_pool) if run.plan_inputs is not None else []
    elif run.plan_inputs is not None and run.plan_inputs.secondary_pool:
        # the market-first chain chose from the keyword research's own pool, so that pool is what is highlighted and counted
        core = pipeline._market_core(report.name)
        secondary_plan = [(f"{core} market {key}", sec) for key, sec in run.plan_inputs.secondary_pool]
    secondary_kws = [kw for kw, _ in secondary_plan] + [kw for kw, _ in topic_secondary]
    # Market-first chain extras: the search demand's related (tertiary) terms are highlighted and
    # counted the same way, and the plan's MSQ headings are reported so the final view can mark them.
    tertiary_terms = [t for t in (getattr(run.plan_inputs, "terms", []) or [])] if run.plan_inputs is not None else []
    msq_headings = [ps["heading"] for ps in ((run.plan or {}).get("sections") or []) if ps.get("msq")]
    # Whether each generated long-tail phrase survived into the finished draft — a literal,
    # whitespace-normalised match, since WRITE freezes a phrase's word order. Reported to the UI
    # and logged; an unused candidate is fine by design (the writer was told to use at most 3 and
    # only where they genuinely fit), so this is visibility, never a failure gate.
    longtail_usage = pipeline._longtail_usage(title, sections, run.longtails)
    used = [t for t in longtail_usage if t["used"]]
    run.logger.info(
        f"[long-tail] the final draft uses {len(used)}/{len(longtail_usage)} candidate phrase(s): "
        + (", ".join(t["keyword"] for t in used) or "(none)")
    )
    # Keyword spans are found server-side (checks.secondary_keyword_spans_in_paragraph — same
    # paragraph-scoped, section-scoped matching the pipeline's own coverage check uses) rather
    # than left to the frontend to re-search for the literal phrase, which finds nothing once a
    # keyword has been naturally reworded (e.g. "the size of the market" for "market size") or
    # when the market's name isn't repeated in every sentence that touches one of its keywords.
    keyword_counts: dict = {}
    display_sections = _display_sections(
        sections, sponsor, report.url, primary_kw, secondary_plan,
        longtails=[t["keyword"] for t in longtail_usage], counts=keyword_counts,
        tertiary_terms=tertiary_terms, topic_secondary=topic_secondary,
    )
    tertiary_total = sum(keyword_counts.get("tertiary", {}).values())
    tertiary_used = len(keyword_counts.get("tertiary", {}))
    run.logger.info(
        f"[keywords] highlighted uses — primary x{keyword_counts.get('primary', 0)}, "
        f"secondary {sum(keyword_counts.get('secondary', {}).values())}x "
        f"({len(keyword_counts.get('secondary', {}))}/{len(secondary_kws)} keywords), "
        f"tertiary {tertiary_total}x ({tertiary_used}/{len(tertiary_terms)} terms), "
        f"long-tail {sum(keyword_counts.get('longtail', {}).values())}x "
        f"({len(keyword_counts.get('longtail', {}))}/{len(longtail_usage)} phrases)"
    )
    if msq_headings:
        run.logger.info("[plan] MSQ headings: " + "; ".join(msq_headings))
    return {
        "sections": display_sections,
        "primary_keyword": primary_kw,
        "secondary_keywords": secondary_kws,
        "tertiary_terms": tertiary_terms,
        "msq_headings": msq_headings,
        "keyword_counts": keyword_counts,
        "long_tail_keywords": [
            {"keyword": t["keyword"], "intent": t["intent"], "used": t["used"]}
            for t in longtail_usage
        ],
    }


@app.post("/finalize")
def finalize(req: FinalizeRequest) -> dict:
    run = _get_run(req.run_token)
    if _topic_mode() and not run.topic_state.get("picked"):
        raise HTTPException(400, "Write the draft for the picked topics first.")
    if not run.title or not run.sections:
        raise HTTPException(400, "No draft yet — finish Step 4 first.")
    assert run.report is not None and run.selection is not None and run.evidence is not None and run.hits is not None
    try:
        if _topic_mode() and run.topic_state.get("picked"):
            run.faq = topic_write.answer_faq(run.report.name, run.sections,
                                             [dict(q) for q in run.topic_state.get("faq_questions") or []], run.logger)
            variety = spelling.detect(" ".join(p.text for p in run.article.paragraphs))
            _, run.faq = spelling.apply([], run.faq, variety, _spelling_keep(run.plan_inputs))
            result = topic_finalize.finalize(run, run.logger)
        else:
            result = pipeline.run_finalize(
                run.article, run.sponsor, run.report,
                run.candidates, run.orient, run.selection, run.hits,
                run.title, run.sections, run.evidence,
                run.filename, run.logger,
                evidence_citations=run.evidence_citations,
                faq=run.faq, longtails=run.longtails,
                plan=run.plan, plan_inputs=run.plan_inputs,
            )
    except (PipelineError, LLMError) as e:
        _emit_run_completed(run, req.run_token, "error", run.created_at, run.title or run.filename, run.sections)
        llm.run_cost_summary(run.logger)  # also frees the tracker on the error path (see run_cost_totals)
        raise _pipeline_failure(run.logger, "finalize", e)
    # The run is kept alive (not popped) so the final page's "Regenerate draft" button can
    # resend /step4 + /finalize against this same token for a different draft — it's still
    # bounded by the normal RUN_TTL_S/200-run eviction in _prune_runs, same as any other run.
    run_totals = llm.run_cost_delta(run.logger)  # what finalize added; taken BEFORE run_cost_summary() pops the tracker (telemetry, below)
    run.logger.info("LLM COST FOR THIS RUN (logs only — not shown in the UI):")
    for line in llm.run_cost_summary(run.logger):
        run.logger.info(line)
    run.logger.info(f"RUN COMPLETE — {result.output_path}")
    # Telemetry (fire-and-forget, telemetry.py): the totals snapshot was taken from the tracker
    # BEFORE run_cost_summary() popped it, so the dashboard sees the same per-run numbers as the log.
    _emit_run_completed(run, req.run_token, "ok", run.created_at, result.title, result.sections, run_totals)
    # Every finished run is saved to disk (run_store), even if no canvas edit ever follows: that is
    # what lets the editor reopen it after a server restart or the run's in-memory TTL expiry.
    _persist_run(req.run_token, run)
    return {"result": _final_payload(run, result)}


def _final_payload(run: RunState, result: pipeline.RevampResult) -> dict:
    """What /finalize returns under "result": the display view, the checks, the citations with their fact text, the report, the FAQ and
    the clients. Shared with the canvas, which sends the same payload after every edit so the final page renders it unchanged."""
    # Map each citation's evidence ID back to its original fact text for a human-readable label
    # in the UI (e.g. a hover tooltip) — the citation itself only carries the ID + paragraph.
    facts_by_id = {str(e.get("id", "")).strip().upper(): e.get("fact", "") for e in (run.selection.get("evidence") or [])}
    # Article-evidence citations carry their CLAIM id (C1, C2, ...); one claim can have up to two backing items.
    for b in run.selection.get("claim_backing") or []:
        cid = str(b.get("claim_id", "")).strip().upper()
        line = f"[{b.get('stance', '')}] {b.get('fact', '')} ({b.get('source', '')})"
        facts_by_id[cid] = f"{facts_by_id[cid]} | {line}" if facts_by_id.get(cid) else line
    citations_out = [
        {"id": c["id"], "paragraph": c["paragraph"], "fact": facts_by_id.get(c["id"], "")}
        for c in result.evidence_citations
    ]
    view = _keyword_view(run, result.report, result.sponsor, result.title, result.sections)
    return {
        "title": result.title,
        **view,
        "report": _report_dict(result.report),
        "checks": [
            {"name": c.name, "passed": c.passed, "detail": c.detail} for c in result.checks
        ],
        "evidence_citations": citations_out,
        "output_filename": result.output_path.name if result.output_path else None,
        "faq": result.faq,
        "clients": _client_dicts(run),
    }


@app.post("/recheck")
async def recheck(run_token: str, file: UploadFile = File(...)) -> dict:
    """Rechecks a humanized draft of a finished run: the .docx is mapped back onto the run's own draft
    shape (recheck.parse), then the run's SOP checks and keyword highlighting are applied to it with
    everything the run knows — plan, fact sheet, evidence, sponsor, report. No LLM or network call."""
    run = _get_run(run_token)
    if run.plan is None or run.plan_inputs is None or not run.title or not run.sections:
        raise HTTPException(400, "Rechecking needs a finished run — finish this run's draft first.")
    assert run.report is not None and run.selection is not None and run.hits is not None
    name = file.filename or "draft.docx"
    if not name.lower().endswith(".docx"):
        raise HTTPException(400, "Please upload a Word document (.docx).")
    raw = await file.read()
    if len(raw) > MAX_UPLOAD_BYTES:
        raise HTTPException(400, "File too large — please upload a .docx under 20MB.")
    if not raw:
        raise HTTPException(400, "Uploaded file is empty.")
    try:
        restated = bool(run.clients) and config.CLIENT_REWRITE
        parsed = recheck_mod.parse(
            raw, run.title, run.sections, run.faq, "" if restated else run.sponsor.text,
            client_urls={l["url"]: l["id"] for c in run.clients for l in c.links} if restated else None,
            report_url=(run.report.url or "") if run.plan_inputs.link_report else "")
    except Exception as e:
        run.logger.error(f"recheck could not read {name}: {type(e).__name__}: {e}", exc_info=True)
        raise HTTPException(400, "This file could not be read as a Word document (.docx). "
                                 "If it came from Google Docs or an older .doc file, re-save it as .docx and try again.")
    check_results = checks.run_checks_v2(
        parsed["title"], parsed["sections"], run.plan, run.plan_inputs, faq=parsed["faq"],
        sponsor_brand_terms=pipeline._brand_terms(run.sponsor), sponsor_text=run.sponsor.text,
        report_text=pipeline._report_text(run.report), report_name=run.report.name,
        selection=run.selection, hits=run.hits, humanized=True, report_url=run.report.url,
    )
    run.logger.info(f"[recheck] humanized draft {name!r}: "
                    f"{sum(1 for c in check_results if c.passed)}/{len(check_results)} checks pass")
    view = _keyword_view(run, run.report, run.sponsor, parsed["title"], parsed["sections"])
    return {"result": {
        "title": parsed["title"],
        **view,
        "report": _report_dict(run.report),
        "checks": [{"name": c.name, "passed": c.passed, "detail": c.detail} for c in check_results],
        "faq": parsed["faq"],
        "notes": parsed["notes"],
        "filename": Path(name).name,
    }}


# ---------------------------------------------------------------- canvas: highlight words in the final draft, get a suggestion, accept it

class CanvasTarget(BaseModel):
    kind: Literal["body", "faq", "title"]
    section: int | None = None
    paragraph: int | None = None
    index: int | None = None


class CanvasSuggestRequest(BaseModel):
    run_token: str | None = None
    target: CanvasTarget
    start: int
    end: int
    quote: str
    instruction: str = ""
    scope: Literal["selection", "paragraph", "section"] = "selection"
    retry_of: str | None = None


class CanvasSourceRequest(BaseModel):
    run_token: str | None = None
    target: CanvasTarget


class CanvasApplyRequest(BaseModel):
    run_token: str | None = None
    suggestion_id: str | None = None
    target: CanvasTarget | None = None
    new_text: str | None = None


def _canvas_run(token: str | None) -> RunState:
    run = _get_run(token)
    if not run.title or not run.sections:
        raise HTTPException(400, "No draft yet — finish Step 4 first.")
    return run


def _canvas_reply(token: str, run: RunState) -> dict:
    """After a change: the checks and the docx again (no LLM), the same payload /finalize returns, the draft saved."""
    assert run.report is not None and run.selection is not None and run.evidence is not None and run.hits is not None
    try:
        if _topic_mode() and run.topic_state.get("picked"):
            result = topic_finalize.finalize(run, run.logger)
        else:
            result = pipeline.refresh_final(
                run.article, run.sponsor, run.report, run.candidates, run.orient, run.selection, run.hits,
                run.title, run.sections, run.evidence, run.filename, run.logger,
                evidence_citations=run.evidence_citations, faq=run.faq, longtails=run.longtails,
                plan=run.plan, plan_inputs=run.plan_inputs,
            )
    except (PipelineError, LLMError) as e:
        raise _pipeline_failure(run.logger, "canvas re-check", e)
    saved = _persist_run(token, run)
    return {"result": _final_payload(run, result), "canvas": {**canvas.status(run), "saved": saved}}


def _canvas_call(fn, *args):
    try:
        return fn(*args)
    except canvas.CanvasError as e:
        raise HTTPException(e.status, e.detail)


@app.post("/canvas/suggest")
def canvas_suggest(req: CanvasSuggestRequest) -> dict:
    run = _canvas_run(req.run_token)
    started = time.time()
    try:
        return _canvas_call(canvas.suggest, run, req.target.model_dump(), req.start, req.end, req.quote, req.instruction,
                            req.scope, req.retry_of, run.logger)
    finally:
        # a suggestion is an LLM call: its cost reaches the dashboard like every step's (nothing is sent when none was made)
        _emit_progress(run.logger, req.run_token, run.title or run.filename, "canvas", started, only_if_spent=True,
                       doc_title=_doc_title(run.article, run.filename))


@app.post("/canvas/source")
def canvas_source(req: CanvasSourceRequest) -> dict:
    return _canvas_call(canvas.source, _canvas_run(req.run_token), req.target.model_dump())


@app.post("/canvas/apply")
def canvas_apply(req: CanvasApplyRequest) -> dict:
    run = _canvas_run(req.run_token)
    if req.suggestion_id:
        _canvas_call(canvas.apply_suggestion, run, req.suggestion_id)
    elif req.target is not None and req.new_text is not None:
        _canvas_call(canvas.apply_manual, run, req.target.model_dump(), req.new_text)
    else:
        raise HTTPException(400, "Send a suggestion_id, or a target with new_text.")
    return _canvas_reply(req.run_token, run)


@app.post("/canvas/undo")
def canvas_undo(req: FinalizeRequest) -> dict:
    run = _canvas_run(req.run_token)
    _canvas_call(canvas.undo, run)
    return _canvas_reply(req.run_token, run)


@app.post("/canvas/revert")
def canvas_revert(req: FinalizeRequest) -> dict:
    run = _canvas_run(req.run_token)
    _canvas_call(canvas.revert, run)
    return _canvas_reply(req.run_token, run)


@app.get("/download/{filename}")
def download(filename: str):
    if Path(filename).name != filename or not filename.lower().endswith(".docx"):
        raise HTTPException(400, "Invalid download filename.")
    path = (OUTPUT_DIR.resolve() / Path(filename).name)
    if OUTPUT_DIR.resolve() not in path.parents or not path.is_file():
        raise HTTPException(404, "File not found. It may have been cleaned up — re-run the pipeline.")
    return FileResponse(
        path,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        filename=path.name,
    )


# ---------------------------------------------------------------- serve the frontend UI (added last so API routes win)

class _RevalidatingStaticFiles(StaticFiles):
    """Without a Cache-Control header browsers cache index.html/app.js heuristically (from
    Last-Modified) and keep showing the old UI after the files are updated, until a hard refresh.
    "no-cache" makes them revalidate on every load — a cheap 304 when nothing changed."""

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-cache"
        return response


_FRONTEND_DIR = Path(__file__).parent.parent / "frontend"
if _FRONTEND_DIR.is_dir():
    app.mount("/", _RevalidatingStaticFiles(directory=str(_FRONTEND_DIR), html=True), name="frontend")
