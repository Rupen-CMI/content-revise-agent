import json
import logging
import re
import time
from datetime import datetime, timezone

from openai import APIConnectionError, APIError, APIStatusError, APITimeoutError, OpenAI

from config import LLM_API_KEY, LLM_BASE_URL, LLM_MODEL, LLM_TIMEOUT_S

_null_logger = logging.getLogger("revamp.null")
_null_logger.addHandler(logging.NullHandler())
_null_logger.propagate = False

def _extra_headers(base_url: str) -> dict[str, str]:
    """Behind the usage proxy, tag calls with this install's id so the dashboard can tie LLM spend to
    the telemetry events. Never sent to DeepSeek itself (dev / --direct builds). Best-effort."""
    if "deepseek.com" in base_url:
        return {}
    try:
        import telemetry
        return {"X-Install-Id": telemetry.install_id()}
    except Exception:
        return {}


# max_retries=0: chat_json's own loop is the ONLY retry layer. The SDK's default (2 hidden retries) multiplied with it, so a
# stalled request could take 3 x 3 x LLM_TIMEOUT_S (27 minutes at 180 s) before the step failed.
_client = OpenAI(base_url=LLM_BASE_URL, api_key=LLM_API_KEY, timeout=LLM_TIMEOUT_S, max_retries=0,
                 default_headers=_extra_headers(LLM_BASE_URL))


class LLMError(RuntimeError):
    pass


class LLMTimeout(LLMError):
    """The model did not answer within the call's timeout."""


# ---------------------------------------------------------------- cost tracking (logs only)
#
# $/1M tokens, confirmed live for THIS account on 2026-10-12: config.LLM_MODEL is "deepseek-chat",
# a legacy alias DeepSeek deprecated 2026-07-24 — a real call's resp.model came back
# "deepseek-flash", so that alias is what's actually billed here now, not whatever "deepseek-chat"
# meant historically. If the account/model ever changes, re-verify with a live call before trusting
# this table (resp.model is logged every call specifically so that drift is visible, not silent).
# Source: https://api-docs.deepseek.com/quick_start/pricing (fetched 2026-10-12).
_PRICING_PER_1M_USD = {
    "deepseek-flash": {
        "off_peak": {"cache_hit": 0.003, "cache_miss": 0.15, "output": 0.60},
        "peak": {"cache_hit": 0.006, "cache_miss": 0.30, "output": 1.20},
    },
}
# "Peak hours are 01:00-04:00 and 06:00-10:00 UTC, Monday-Friday, excluding Chinese public
# holidays" (per the pricing page). Holiday exclusions aren't modeled — a rare, small inaccuracy
# versus the complexity of a holiday calendar for a cost ESTIMATE, not an invoice.
_PEAK_UTC_WINDOWS = ((1, 4), (6, 10))


def _is_peak(dt: datetime) -> bool:
    if dt.weekday() >= 5:  # Sat/Sun
        return False
    hour = dt.hour
    return any(start <= hour < end for start, end in _PEAK_UTC_WINDOWS)


def _call_cost(model: str, prompt_tokens: int, completion_tokens: int, cached_tokens: int) -> float | None:
    """USD cost of one call, or None if `model` isn't in the pricing table (unpriced rather than
    silently wrong — an unlisted/renamed model must not be charged at another model's rate)."""
    table = _PRICING_PER_1M_USD.get(model)
    if table is None:
        return None
    rates = table["peak" if _is_peak(datetime.now(timezone.utc)) else "off_peak"]
    cache_miss_tokens = max(0, prompt_tokens - cached_tokens)
    cost = (
        cached_tokens * rates["cache_hit"]
        + cache_miss_tokens * rates["cache_miss"]
        + completion_tokens * rates["output"]
    ) / 1_000_000
    return cost


class RunCost:
    """Accumulates $ across every LLM call sharing one run logger (see new_run_logger /
    _run_cost_for). Logs-only — never shown in the UI, never affects pipeline behavior."""

    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.reported = 0  # calls[:reported] have already been sent to the dashboard (see run_cost_delta)

    def add(self, call_name: str, model: str, prompt_tokens: int, completion_tokens: int, cached_tokens: int, cost: float | None) -> None:
        self.calls.append({
            "call_name": call_name, "model": model, "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens, "cached_tokens": cached_tokens, "cost": cost,
        })

    def total(self) -> float | None:
        costs = [c["cost"] for c in self.calls]
        return None if any(c is None for c in costs) else sum(costs)

    def summary_lines(self) -> list[str]:
        lines = [
            f"  {c['call_name']:<8} {c['model']:<16} prompt={c['prompt_tokens']:>6} "
            f"(cached={c['cached_tokens']:>6}) completion={c['completion_tokens']:>6}  "
            + (f"${c['cost']:.6f}" if c["cost"] is not None else "(unpriced model)")
            for c in self.calls
        ]
        total = self.total()
        lines.append(f"  TOTAL: " + (f"${total:.6f}" if total is not None else "(unpriced — see per-call lines)"))
        return lines


_run_costs: dict[int, RunCost] = {}


def _run_id_of(logger: logging.Logger) -> int | None:
    """new_run_logger() hands out a logging.LoggerAdapter carrying a distinct run id per run (see
    its docstring — the plain Logger it wraps is a process-wide singleton and can't be used for
    this). A bare Logger (e.g. in a unit test that didn't go through new_run_logger) has no run id
    at all — cost tracking degrades to a fresh, un-shared tracker per call rather than raising."""
    extra = getattr(logger, "extra", None)
    return extra.get("revamp_run_id") if extra else None


def _run_cost_for(logger: logging.Logger) -> RunCost:
    run_id = _run_id_of(logger)
    if run_id is None:
        return RunCost()
    tracker = _run_costs.get(run_id)
    if tracker is None:
        tracker = _run_costs[run_id] = RunCost()
    return tracker


def run_cost_totals(logger: logging.Logger) -> dict:
    """Snapshot (peek, NOT pop) of a run's accumulated cost/token totals, for telemetry
    (main.py /finalize). Must be called BEFORE run_cost_summary(), which pops the tracker.
    Degrades to zeros/None — never raises — when nothing was recorded for this run."""
    run_id = _run_id_of(logger)
    tracker = _run_costs.get(run_id) if run_id is not None else None
    return _totals_of(tracker.calls if tracker else [], known=tracker is not None)


def _totals_of(calls: list[dict], known: bool = True) -> dict:
    costs = [c["cost"] for c in calls]
    return {
        "calls": len(calls),
        # None = "unknown" (no tracker at all, or a call on a model with no price), never a silent 0
        "cost_usd": (None if any(c is None for c in costs) else sum(costs)) if known else None,
        "prompt_tokens": sum(c["prompt_tokens"] for c in calls),
        "completion_tokens": sum(c["completion_tokens"] for c in calls),
        "cached_tokens": sum(c["cached_tokens"] for c in calls),
    }


def run_cost_delta(logger: logging.Logger) -> dict:
    """Cost/token totals of only the LLM calls made since the previous run_cost_delta() for this run, and
    marks them as reported. Same shape as run_cost_totals(). This is what telemetry sends after every
    step, so the dashboard SUMS what each step added and never double counts. It stays correct when the
    tracker is popped by run_cost_summary() and a later "Regenerate draft" starts a fresh one: a fresh
    tracker simply starts counting from its first call again. Never raises."""
    run_id = _run_id_of(logger)
    tracker = _run_costs.get(run_id) if run_id is not None else None
    if tracker is None:
        return _totals_of([], known=False)
    end = len(tracker.calls)  # snapshot: calls from other threads may still be appended
    calls = tracker.calls[tracker.reported:end]
    tracker.reported = end
    return _totals_of(calls)


def run_cost_summary(logger: logging.Logger) -> list[str]:
    """Called once at the end of a run (main.py, right before "RUN COMPLETE") to log the total."""
    run_id = _run_id_of(logger)
    tracker = _run_costs.pop(run_id, None) if run_id is not None else None  # pop: free it, this run is done
    return tracker.summary_lines() if tracker else ["  (no LLM calls recorded for this run)"]


def drop_run_cost(logger: logging.Logger) -> None:
    """Free a run's tracker without logging it (main._prune_runs: the run left memory; a restored run gets a fresh logger and
    therefore a fresh tracker, so this one would never be read again)."""
    run_id = _run_id_of(logger)
    if run_id is not None:
        _run_costs.pop(run_id, None)


def _parse_json(text: str) -> dict:
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", (text or "").strip())
    try:
        return json.loads(text)
    except json.JSONDecodeError as e:
        # A model sometimes closes a complete answer with one bracket too many ("...]}]}}"), and repeats it on every retry. The answer
        # itself is whole, so it is read; trailing text that is anything but stray closing brackets still fails.
        if e.msg != "Extra data":
            raise
        value, end = json.JSONDecoder().raw_decode(text)
        if isinstance(value, dict) and not text[end:].strip(" \n\r\t}]"):
            return value
        raise


def _status_retryable(e: APIStatusError) -> bool:
    """A busy (429) or failing (5xx) model server is worth asking again; a rejected request (400/401/402/...) is not. The usage proxy
    says so itself in x-should-retry (it answers a spent budget with 429 and x-should-retry: false), which wins when present."""
    hint = (getattr(getattr(e, "response", None), "headers", None) or {}).get("x-should-retry")
    if hint in ("true", "false"):
        return hint == "true"
    return e.status_code == 429 or e.status_code >= 500


def chat_json(
    system: str, user: str, *, temperature: float = 0.3, retries: int = 2,
    call_name: str = "call", logger: logging.Logger = _null_logger, max_tokens: int | None = None,
    reasoning_effort: str = "", timeout_s: float | None = None,
    retry_timeouts: bool = True,
) -> dict:
    logger.info(f"--- LLM call: {call_name} (model={LLM_MODEL}, temperature={temperature}, reasoning_effort={reasoning_effort or 'off'}) ---")
    logger.info(f"[{call_name}] SYSTEM PROMPT:\n{system}")
    logger.info(f"[{call_name}] USER PROMPT:\n{user}")

    messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    last_error: Exception | None = None
    for attempt in range(retries + 1):
        t0 = time.time()
        try:
            client = _client.with_options(timeout=timeout_s) if timeout_s else _client
            resp = client.chat.completions.create(
                model=LLM_MODEL,
                messages=messages,
                temperature=temperature,
                response_format={"type": "json_object"},
                **({"max_tokens": max_tokens} if max_tokens else {}),
                **({"reasoning_effort": reasoning_effort} if reasoning_effort else {}),
            )
        except APITimeoutError as e:
            # A stalled connection is a transport problem, not a bad answer: ask again (the same request) unless the caller opts out.
            logger.error(f"[{call_name}] request to {LLM_BASE_URL} timed out after {timeout_s or LLM_TIMEOUT_S}s (attempt {attempt + 1}): {e}")
            if retry_timeouts and attempt < retries:
                continue
            raise LLMTimeout(f"'{call_name}' call to the model timed out after {timeout_s or LLM_TIMEOUT_S}s, {attempt + 1} times") from e
        except APIStatusError as e:
            logger.error(f"[{call_name}] model server returned HTTP {e.status_code} (attempt {attempt + 1}): {e}", exc_info=True)
            if attempt < retries and _status_retryable(e):
                time.sleep(min(5 * (attempt + 1), 15))
                continue
            raise LLMError(f"'{call_name}' call failed: model server returned HTTP {e.status_code} ({e})") from e
        except APIConnectionError as e:
            # The connection dropped or never completed (seen: large requests to the proxy dropped after ~19 s for a few minutes, then fine
            # again). The same request is asked again on a fresh connection after a short pause before the step fails.
            logger.error(f"[{call_name}] could not reach the model server at {LLM_BASE_URL} (attempt {attempt + 1}): {e}")
            if attempt < retries:
                time.sleep(min(5 * (attempt + 1), 15))
                continue
            raise LLMError(
                f"'{call_name}' call could not reach the model server at {LLM_BASE_URL}, {attempt + 1} times. "
                "Check the internet connection and try the step again."
            ) from e
        except APIError as e:
            logger.error(f"[{call_name}] could not reach the model server at {LLM_BASE_URL}: {e}", exc_info=True)
            raise LLMError(
                f"'{call_name}' call could not reach the model server at {LLM_BASE_URL}. "
                "Check the internet connection and that the API key/balance is valid."
            ) from e
        elapsed = time.time() - t0
        # An overloaded service can answer HTTP 200 with no answer in the body: a temporary server failure, not a bad answer.
        choices = getattr(resp, "choices", None)
        content = getattr(getattr(choices[0], "message", None), "content", None) if choices else None
        if not content or not str(content).strip():
            logger.error(f"[{call_name}] the model service sent an empty reply (attempt {attempt + 1}); asking again")
            if attempt < retries:
                time.sleep(min(5 * (attempt + 1), 15))
                continue
            raise LLMError(f"'{call_name}' call got an empty reply from the model service {attempt + 1} times (the service is busy)")
        usage = resp.usage
        prompt_tokens = getattr(usage, "prompt_tokens", 0) or 0
        completion_tokens = getattr(usage, "completion_tokens", 0) or 0
        cached_tokens = getattr(getattr(usage, "prompt_tokens_details", None), "cached_tokens", None) or 0
        reasoning_tokens = getattr(getattr(usage, "completion_tokens_details", None), "reasoning_tokens", None) or 0
        actual_model = resp.model or LLM_MODEL  # log what was ACTUALLY billed, not the alias requested —
        # deepseek-chat silently routes to a different real model; pricing must key off that, not the alias.
        cost = _call_cost(actual_model, prompt_tokens, completion_tokens, cached_tokens)
        _run_cost_for(logger).add(call_name, actual_model, prompt_tokens, completion_tokens, cached_tokens, cost)
        logger.info(
            f"[{call_name}] attempt {attempt + 1}: {elapsed:.1f}s, model={actual_model}, "
            f"tokens prompt={prompt_tokens} (cached={cached_tokens}) completion={completion_tokens}, reasoning_tokens={reasoning_tokens}, "
            + (f"cost=${cost:.6f}" if cost is not None else "cost=unpriced (model not in _PRICING_PER_1M_USD)")
        )
        logger.info(f"[{call_name}] RAW RESPONSE:\n{content}")
        try:
            parsed = _parse_json(content)
        except json.JSONDecodeError as e:
            last_error = e
            logger.info(f"[{call_name}] JSON parse failed: {e}; retrying")
            near = (content or "")[max(0, e.pos - 80):e.pos + 40].replace("\n", " ")
            messages = messages[:2] + [
                {"role": "assistant", "content": content or ""},
                {"role": "user", "content": (
                    f"That was not valid JSON ({e.msg}, near: ...{near}...). Return the COMPLETE answer again as one valid JSON object in "
                    "the exact shape asked for. Every list item that is an object is written as an object, never as text holding JSON; "
                    "every object and list is closed before the next one starts; and each section stays its own item of its list.")},
            ]
            continue
        logger.info(f"[{call_name}] PARSED JSON:\n{json.dumps(parsed, indent=2, ensure_ascii=False)}")
        return parsed
    raise LLMError(f"model did not return valid JSON after {retries + 1} attempts: {last_error}")
