"""llm.chat_json: a timeout is asked again only when the caller allows it, and always surfaces as LLMTimeout."""
import sys
from pathlib import Path

import httpx
import openai
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import llm  # noqa: E402


class _FakeClient:
    def __init__(self):
        self.calls = 0
        self.chat = self
        self.completions = self

    def with_options(self, **kw):
        return self

    def create(self, **kw):
        self.calls += 1
        raise openai.APITimeoutError(request=httpx.Request("POST", "http://x"))


@pytest.mark.parametrize("retry_timeouts,expected_calls", [(False, 1), (True, 3)])
def test_timeout_retry_flag(monkeypatch, retry_timeouts, expected_calls):
    fake = _FakeClient()
    monkeypatch.setattr(llm, "_client", fake)
    with pytest.raises(llm.LLMTimeout):
        llm.chat_json("s", "u", retries=2, timeout_s=5, retry_timeouts=retry_timeouts)
    assert fake.calls == expected_calls
