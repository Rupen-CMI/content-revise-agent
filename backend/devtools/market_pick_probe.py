"""Runs Step 1's market identification (orient, catalog match, tiering) on several articles (.docx, .log or .txt) and prints
what it picked for each. Calls the paid LLM API once or more per article.

Usage (from backend/):
    python devtools/market_pick_probe.py <a.docx> [<b.docx> ...] [--out results.json]
"""
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

import pipeline
from docx_io import Paragraph, SourceArticle, read_docx
from pipeline_log import new_run_logger


def _split_paras(lines: list[str]) -> list[str]:
    return [p.strip() for p in re.split(r"\n\s*\n", "\n".join(lines)) if p.strip()]


def load(path):
    """Returns (article, sponsor) for a .docx, .log (past run log) or .txt file; sponsor is None when none is found."""
    path = Path(path)
    ext = path.suffix.lower()
    if ext == ".docx":
        article = read_docx(str(path))
        return article, next((p for p in article.paragraphs if p.links), None)
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    if ext == ".txt":
        title = lines[0].strip() if lines else ""
        rest = lines[1:]
        if "CLIENT:" in rest:
            k = rest.index("CLIENT:")
            body, sponsor_text = rest[:k], " ".join(s.strip() for s in rest[k + 1:] if s.strip())
        else:
            body, sponsor_text = rest, ""
    else:
        title = next((l[len("ARTICLE TITLE: "):].strip() for l in lines if l.startswith("ARTICLE TITLE: ")), "")
        start = lines.index("ARTICLE BODY:") + 1 if "ARTICLE BODY:" in lines else len(lines)
        end = next((i for i in range(start, len(lines))
                    if lines[i].startswith("CLIENT PARAGRAPH") or "PARAGRAPH THAT MUST STAY" in lines[i]), len(lines))
        body, sponsor_lines = lines[start:end], []
        for l in lines[end + 1:]:
            if not l.strip():
                if sponsor_lines:
                    break
                continue
            sponsor_lines.append(l.strip())
        sponsor_text = " ".join(sponsor_lines)
    paragraphs = [Paragraph(index=i, text=t, links=[]) for i, t in enumerate(_split_paras(body))]
    sponsor = Paragraph(index=len(paragraphs), text=sponsor_text, links=[]) if sponsor_text else None
    return SourceArticle(title=title, paragraphs=paragraphs), sponsor


def main() -> None:
    args = sys.argv[1:]
    out_path = None
    if "--out" in args:
        i = args.index("--out")
        out_path = Path(args[i + 1])
        del args[i:i + 2]
    if not args:
        print(__doc__)
        sys.exit(1)

    logger, log_path = new_run_logger()
    print(f"logging to {log_path}")
    results = []
    for arg in args:
        path = Path(arg)
        try:
            article, sponsor = load(path)
            if sponsor is None:
                print(f"\n{path.name}: no client paragraph found, skipped")
                continue
            orient = pipeline.run_orient(article, sponsor, logger)
            cands = pipeline.run_match_catalog(orient, logger)
            tiered = pipeline.run_tier_catalog(orient, article, cands, logger)
            row = {
                "file": path.name,
                "title": str(getattr(article, "title", "")),
                "topic_summary": orient.get("topic_summary"),
                "own_market": orient.get("own_market"),
                "candidate_markets": orient.get("candidate_markets"),
                "tier1_suggested": (orient.get("suggested_markets") or {}).get("tier1"),
                "top_candidates": [c.keyword for c in cands[:8]],
                "tiered": [f"{c.keyword} ({getattr(c, 'tier', None)})" for c in tiered],
            }
            results.append(row)
            print(f"\n=== {row['file']}")
            for key, value in row.items():
                if key != "file":
                    print(f"{key}: {value}")
        except Exception as exc:
            print(f"\n{path.name}: ERROR {type(exc).__name__}: {exc}")
    if out_path:
        out_path.write_text(json.dumps(results, indent=2, default=str))
        print(f"\nsaved {out_path}")


if __name__ == "__main__":
    main()
