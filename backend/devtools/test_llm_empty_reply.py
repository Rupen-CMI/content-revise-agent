"""Offline: a 200 reply with no answer from the model service is retried, then reported as 'busy'.
Run: backend\\venv\\Scripts\\python.exe backend\\devtools\\test_llm_empty_reply.py (with MONITOR_URL empty)."""
import os
import sys
from types import SimpleNamespace as NS

os.environ["MONITOR_URL"] = ""
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import llm


def fake_client(replies):
    """Stands in for llm._client; `replies` yields one response object per request."""
    client = NS(chat=NS(completions=NS(create=lambda **kw: next(replies))))
    client.with_options = lambda **kw: client
    return client


def forever(obj):
    while True:
        yield obj


empty = NS(choices=None, usage=None, model=None)
good = NS(choices=[NS(message=NS(content='{"ok": 1}'))],
          usage=NS(prompt_tokens=0, completion_tokens=0), model="deepseek-flash")
llm.time.sleep = lambda s: None

llm._client = fake_client(iter([empty, good]))
assert llm.chat_json("s", "u") == {"ok": 1}

llm._client = fake_client(forever(empty))
try:
    llm.chat_json("s", "u")
except llm.LLMError as e:
    error = e
else:
    raise AssertionError("expected LLMError")
assert "empty reply" in str(error) and "3 times" in str(error), error

# The other shapes of "no usable answer".
for bad in (None, NS(choices=[]), NS(choices=[NS(message=None)]),
            NS(choices=[NS(message=NS(content=None))]), NS(choices=[NS(message=NS(content="  \n"))])):
    llm._client = fake_client(iter([bad, good]))
    assert llm.chat_json("s", "u") == {"ok": 1}, bad

try:
    import main
except Exception as e:
    print(f"main not importable, classification not checked: {e!r}")
else:
    assert main._classify_failure(error)[0] == "llm_busy"
    print("classification checked: llm_busy")
print("OK")
