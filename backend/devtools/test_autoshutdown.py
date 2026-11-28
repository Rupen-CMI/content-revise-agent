"""Auto-shutdown clock: heartbeats register tabs but are not API activity; real API calls are; the last
tab closing clears the clock. No network, no LLM."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient  # noqa: E402

import main  # noqa: E402

FAILURES = []


def check(name, ok, detail=""):
    print(("PASS  " if ok else "FAIL  ") + name + ("" if ok else f"  -- {detail}"))
    if not ok:
        FAILURES.append(name)


client = TestClient(main.app)


def reset(activity):
    main._tabs.clear()
    main._last_api_activity = activity


# 1. A heartbeat is not API activity.
reset(0.0)
client.post("/app/heartbeat?tab=a")
check("heartbeat registers tab, leaves API clock alone",
      "a" in main._tabs and main._last_api_activity == 0.0,
      f"tabs={dict(main._tabs)} activity={main._last_api_activity}")

# 2. A real API call counts.
reset(0.0)
client.get("/health")
check("GET /health counts as API activity", main._last_api_activity > 0,
      f"activity={main._last_api_activity}")

# 3. Last tab closing clears the clock.
reset(0.0)
client.post("/app/heartbeat?tab=a")
main._last_api_activity = 12345.0
client.post("/app/heartbeat?tab=a&closing=1")
check("last tab closing clears the clock",
      not main._tabs and main._last_api_activity == 0.0,
      f"tabs={dict(main._tabs)} activity={main._last_api_activity}")

# 4. Another tab still open: clock untouched.
reset(0.0)
client.post("/app/heartbeat?tab=a")
client.post("/app/heartbeat?tab=b")
main._last_api_activity = 12345.0
client.post("/app/heartbeat?tab=a&closing=1")
check("closing one of two tabs leaves the clock",
      "b" in main._tabs and main._last_api_activity == 12345.0,
      f"tabs={dict(main._tabs)} activity={main._last_api_activity}")

# 5. No heartbeat ever registered: the API clock is the only signal, left alone.
reset(12345.0)
client.post("/app/heartbeat?tab=zzz&closing=1")
check("closing an unregistered tab leaves the clock",
      main._last_api_activity == 12345.0, f"activity={main._last_api_activity}")

print()
print(f"{5 - len(FAILURES)}/5 passed" if FAILURES else "all passed")
if FAILURES:
    sys.exit(1)
