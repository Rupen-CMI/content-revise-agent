"""Offline test: Step 1's market guess sees what the client sells (client brief read before the market is chosen).

Run from backend/: python devtools/test_orient_client_brief.py
"""
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import clients  # noqa: E402
import external_reports  # noqa: E402
import llm  # noqa: E402
import pipeline  # noqa: E402
from docx_io import Link, Paragraph, SourceArticle  # noqa: E402

LOG = logging.getLogger("test_orient_client_brief")
FAILURES: list[str] = []


def check(name: str, ok: bool) -> None:
    print(f"{'PASS' if ok else 'FAIL'}  {name}")
    if not ok:
        FAILURES.append(name)


OFFER = "sells a hosted service for sending documents without a machine"
para = Paragraph(index=0, text="Teams can use acme tools here.", links=[Link(anchor="acme tools", url="https://acme.example/blog/x")])
art = SourceArticle(title="T", paragraphs=[para])
client_list, _ = clients.build_clients(art, [0])
captured: list[str] = []


def fake_chat(system, user, **kw):
    captured.append(user)
    if kw.get("call_name") == "client_briefs":
        return {"briefs": [{"client": client_list[0].id, "name": "Acme", "offer": OFFER, "category": "software vendor",
                            "market_fit": "unknown", "bridge": ""}]}
    return {"candidate_markets": [], "client_offer": "x", "client_field": "same"}


llm.chat_json = fake_chat
external_reports.read_page = lambda url, logger: "Acme " + OFFER + ". " * 3
clients._browser_text = lambda url, logger: ("", "")  # offline: never open the real browser
clients._pages = lambda c, logger: "PAGE https://acme.example/:\nAcme " + OFFER

clients.run_briefs(client_list, "", LOG)
check("empty market sends 'not chosen yet'", "not chosen yet" in captured[-1] and "unknown" in captured[-1])
check("brief stored on the client", bool(client_list[0].brief))

captured.clear()
try:
    pipeline.run_orient(art, para, LOG, clients=client_list)
except Exception as e:  # later steps need no stubbing here; the prompt is already captured
    LOG.info(f"orient stopped after the call: {type(e).__name__}")
check("orient prompt holds the client's offer", bool(captured) and client_list[0].brief["offer"] in captured[0])

captured.clear()
try:
    pipeline.run_orient(art, para, LOG)
except Exception as e:
    LOG.info(f"orient stopped after the call: {type(e).__name__}")
check("orient prompt says (none) without clients", bool(captured) and "CLIENT BRIEF" in captured[0] and "\n(none)" in captured[0])

print("FAILED: " + ", ".join(FAILURES) if FAILURES else "ALL PASS")
sys.exit(1 if FAILURES else 0)
