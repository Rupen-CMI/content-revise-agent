"""Standalone stealth-browser fetcher, run by a python that has patchright and httpx (imports nothing from the backend).
Finds each rival research firm's report page through Google and stores its text in a JSON file keyed by host."""
import argparse, sys, json, re, html, os, time, random
from pathlib import Path
from urllib.parse import quote_plus
from html.parser import HTMLParser
from patchright.sync_api import sync_playwright
import httpx

HOSTS = "marketsandmarkets fortunebusinessinsights imarcgroup mordorintelligence grandviewresearch marketresearchfuture industryarc researchandmarkets precedenceresearch technavio statista gminsights pristinemarketinsights skyquestt alliedmarketresearch expertmarketresearch custommarketinsights researchnester businessresearchinsights thebusinessresearchcompany verifiedmarketreports futuremarketinsights cognitivemarketresearch credenceresearch".split()
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"
SKIP = {"script", "style", "nav", "footer", "header", "noscript", "svg", "form", "select", "button", "iframe"}
BLOCK = {"p", "div", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "br", "section", "table", "ul", "ol", "article", "dt", "dd"}


def launch(pw, profile, ext):
    args = ["--profile-directory=Default"]
    if ext and os.path.isfile(os.path.join(ext, "manifest.json")):
        args += ["--load-extension=" + ext, "--disable-extensions-except=" + ext]
    return pw.chromium.launch_persistent_context(str(profile), headless=False, no_viewport=True, args=args)


def blocked(page):
    try:
        t = page.inner_text("body")[:3000].lower()
    except Exception:
        t = ""
    return "/sorry/" in page.url or "unusual traffic" in t


def consent(page):
    for sel in ['button:has-text("Accept all")', 'button:has-text("I agree")', '#L2AGLb']:
        try:
            b = page.locator(sel).first
            if b.is_visible(timeout=1500):
                b.click(); page.wait_for_timeout(1500); return True
        except Exception:
            pass
    return False


def human(page):
    for _ in range(random.randint(2, 4)):
        page.mouse.wheel(0, random.randint(300, 900))
        page.wait_for_timeout(random.randint(700, 2000))


class TP(HTMLParser):
    def __init__(s):
        super().__init__(); s.out = []; s.skip = 0

    def handle_starttag(s, t, a):
        if t in SKIP: s.skip += 1
        elif t in BLOCK: s.out.append("\n")
        elif t in ("td", "th"): s.out.append(" | ")

    def handle_endtag(s, t):
        if t in SKIP: s.skip = max(0, s.skip - 1)
        elif t in BLOCK: s.out.append("\n")

    def handle_data(s, d):
        if not s.skip: s.out.append(d)


def clean(t):
    t = html.unescape(t); t = re.sub(r"[ \t\xa0]+", " ", t)
    out = []
    for l in (x.strip() for x in t.split("\n")):
        if l and (not out or out[-1] != l): out.append(l)
    return "\n".join(out)


def html2text(h):
    p = TP(); p.feed(h); return clean("".join(p.out))


def parts(t):
    l = t.lower()
    return {
        "description": bool(re.search(r"market (overview|description|scope|definition)|executive summary|the global .{0,80}market (size|was|is)", l)),
        "segmentation": bool(re.search(r"segment(ation)?\b", l)) and bool(re.search(r"by (type|application|region|end|industry|component|technology|channel|product|format|service|medium)", l)),
        "toc": bool(re.search(r"table of contents?", l)) and bool(re.search(r"\n\s*(1\.|chapter 1|1\.1|1 )\s*(introduction|research|executive|preface|overview)", l)),
        "faq": bool(re.search(r"\bfaqs?\b|frequently asked", l)),
        "market_size_cagr": bool(re.search(r"cagr", l)) and bool(re.search(r"(usd|us\$|\$)\s?[\d.,]+\s?(billion|million|bn|mn|trillion)", l)),
        "key_players": bool(re.search(r"key players|major players|leading players|key companies|competitive landscape|market players|top companies", l)),
        "regional": bool(re.search(r"north america", l)) and bool(re.search(r"asia.?pacific|europe", l)),
    }


def ok(t):
    l = t.lower()[:2500]
    return len(t) > 1500 and not any(x in l for x in ["just a moment", "access denied", "verify you are human", "attention required"])


def norm(s):
    s = re.sub(r"(?<=[a-z])-(?=[a-z])", "", s.lower())
    return s.replace("-", " ").replace("_", " ").replace("%20", " ")


def words(term):
    ws = [w for w in norm(term).split() if w not in {"market", "markets", "global"}]
    return [w[:-1] if len(w) > 3 and w.endswith("s") else w for w in ws]


def matches(text, term):
    n = norm(text); w = words(term)
    return bool(w) and all(x in n for x in w)


JS = """() => { for (const s of ['nav','footer','header','script','style','noscript']) document.querySelectorAll(s).forEach(e=>e.remove()); return document.body.innerText }"""
TABS = ["Table of Contents", "Table of Content", "TOC", "Segmentation", "Report Scope", "Scope", "FAQ", "FAQs", "Methodology", "Description", "Overview", "Contents"]


def browser_fetch(page, url):
    page.goto(url, timeout=60000, wait_until="domcontentloaded"); page.wait_for_timeout(6000)
    for sel in ['button:has-text("Accept")', 'button:has-text("Agree")', '#onetrust-accept-btn-handler']:
        try:
            b = page.locator(sel).first
            if b.is_visible(timeout=800): b.click(); page.wait_for_timeout(800)
        except Exception: pass
    human(page)
    start = page.url.split("#")[0]
    chunks = []
    for t in TABS:
        try:
            loc = page.locator(f'a:text-is("{t}"), button:text-is("{t}"), li:text-is("{t}"), div[role=tab]:text-is("{t}"), span:text-is("{t}")').first
            if loc.is_visible(timeout=700):
                if loc.evaluate("e => { const a = e.closest('a'); return !!(a && a.href && !a.href.startsWith('javascript') && a.href.split('#')[0] !== location.href.split('#')[0]); }"):
                    continue
                loc.click(timeout=3000); page.wait_for_timeout(1800)
                if page.url.split("#")[0] != start:
                    page.goto(start, timeout=60000, wait_until="domcontentloaded"); page.wait_for_timeout(3000)
                    continue
                chunks.append(f"\n\n=== TAB: {t} ===\n" + page.evaluate("() => document.body.innerText"))
        except Exception: pass
    return clean(page.evaluate(JS) + "".join(chunks)), len(chunks)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--core", required=True)
    ap.add_argument("--parents", default="[]")
    ap.add_argument("--out", required=True)
    ap.add_argument("--profile", required=True)
    ap.add_argument("--extension", default="")
    ap.add_argument("--skip-hosts", default="[]")
    a = ap.parse_args()
    core = a.core; parents = json.loads(a.parents) or []
    skip = set(json.loads(a.skip_hosts) or [])
    SJ = Path(a.out); SJ.parent.mkdir(parents=True, exist_ok=True)
    Path(a.profile).mkdir(parents=True, exist_ok=True)
    res = json.loads(SJ.read_text("utf-8")) if SJ.exists() else {}

    def save(): SJ.write_text(json.dumps(res, indent=1, ensure_ascii=False), "utf-8")

    with sync_playwright() as pw:
        ctx = launch(pw, a.profile, a.extension)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        first = True
        for h in HOSTS:
            if h in res or h in skip: continue
            if not first:
                w = random.uniform(7, 15); print(f"wait {w:.0f}s", flush=True); time.sleep(w)
            first = False
            ors = " OR ".join(f'"{t}"' for t in [core] + parents[:2])
            q = f'site:{h}.com ({ors}) market' if parents else f'site:{h}.com "{core}" market'
            e = dict(host=h + ".com", query=q, candidates=[], url=None, title=None, relation=None, method=None, chars=0, parts={}, note="", text="")
            page.goto("https://www.google.com/search?q=" + quote_plus(q) + "&hl=en&num=10", timeout=60000)
            page.wait_for_timeout(random.randint(2500, 4500)); consent(page)
            if blocked(page):
                save(); print("BLOCKED at", h, flush=True); ctx.close(); sys.exit(2)
            try: page.wait_for_selector('a:has(h3)', timeout=15000)
            except Exception: pass
            items = page.evaluate("""() => [...document.querySelectorAll('a')].filter(a => a.querySelector('h3')).map(a => [a.href, a.querySelector('h3').innerText, (a.querySelector('cite')||{}).textContent||''])""")
            cands = [(i, t, c) for i, (u, t, c) in enumerate(items) if h in c.lower().replace(" ", "")][:8]
            e["candidates"] = [[t, c] for i, t, c in cands]
            pick = None
            for i, t, c in cands:
                if matches(t + " " + c, core): pick = (i, t, c); e["relation"] = "core"; break
            if not pick:
                for p in parents:
                    pick = next(((i, t, c) for i, t, c in cands if matches(t + " " + c, p)), None)
                    if pick: e["relation"] = "parent:" + p; break
            if not pick:
                loose = " ".join(words(core)[:2])
                pick = next(((i, t, c) for i, t, c in cands if matches(t + " " + c, loose)), None)
                if pick: e["relation"] = "loose"
            if not pick:
                e["note"] = "no matching result"; res[h] = e; save(); print(h, len(items), "no pick", flush=True); continue
            e["title"] = pick[1]
            try:
                with page.expect_navigation(timeout=45000, wait_until="domcontentloaded"):
                    page.locator('a:has(h3)').nth(pick[0]).click()
                page.wait_for_timeout(4000)
                u = page.url
                if "srsltid" in u: u = u.split("?")[0]
                e["url"] = u
            except Exception as ex:
                e["note"] = "click failed: " + str(ex)[:80]; res[h] = e; save(); print(h, "click failed", flush=True); continue
            text = ""
            try:
                r = httpx.get(e["url"], headers={"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9"}, follow_redirects=True, timeout=30)
                if r.status_code == 200: text = html2text(r.text)
            except Exception as ex: e["note"] = "httpx err: " + str(ex)[:60]
            if ok(text): e["method"] = "httpx"
            else:
                try:
                    text, n = browser_fetch(page, e["url"])
                    if ok(text): e["method"] = "browser"; e["note"] = "tabs clicked: %d" % n
                    else: e["method"] = "blocked"; e["note"] = "page blocked/too short: " + text[:100].replace("\n", " "); text = ""
                except Exception as ex:
                    e["method"] = "blocked"; e["note"] = str(ex)[:100]; text = ""
                time.sleep(random.uniform(7, 15))
            if text:
                e["text"] = text; e["chars"] = len(text); e["parts"] = parts(text)
            res[h] = e; save()
            print(h, e["relation"], e["method"], e["chars"], e["url"], flush=True)
        ctx.close()


if __name__ == "__main__":
    main()
