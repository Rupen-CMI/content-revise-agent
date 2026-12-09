"""Reads a blog already published on CMI's site into a SourceArticle.

The result has the same shape read_docx gives for a .docx, so the client
links are found the same way afterwards.
"""

import logging
import re
from urllib.parse import urljoin, urlparse

import httpx
from bs4 import BeautifulSoup

from config import is_cmi_url
from docx_io import Link, Paragraph, SourceArticle

log = logging.getLogger(__name__)

_BLOCK_TAGS = ["p", "h2", "h3", "h4", "h5", "h6", "li", "tr"]
_SKIP_HREF = ("mailto:", "tel:", "javascript:", "#")
_NO_TEXT = "This page does not look like a CMI blog post: no article text was found."


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def fetch_cmi_blog(url: str) -> SourceArticle:
    url = (url or "").strip()
    if url and "://" not in url:
        url = "https://" + url
    if not is_cmi_url(url) or "/blog/" not in urlparse(url).path:
        raise ValueError("Please paste a blog link from coherentmarketinsights.com (its address contains /blog/).")

    try:
        resp = httpx.get(url, headers={"User-Agent": "Mozilla/5.0"}, follow_redirects=True, timeout=30)
    except httpx.HTTPError as e:
        log.warning("blog fetch failed for %s: %s", url, e)
        raise ValueError("Could not open this blog link. Check the link and try again.")
    if resp.status_code != 200:
        log.warning("blog fetch got status %s for %s", resp.status_code, url)
        raise ValueError("Could not open this blog link. Check the link and try again.")

    page_url = str(resp.url)
    soup = BeautifulSoup(resp.text, "lxml")

    h1 = soup.find("h1")
    title = _clean(h1.get_text(" ", strip=True)) if h1 else ""
    containers = soup.select('[class*="articleBody"]')
    if not containers or not title:
        raise ValueError(_NO_TEXT)

    paragraphs: list[Paragraph] = []
    for container in containers:
        for el in container.find_all(_BLOCK_TAGS):
            # Skip blocks nested in another counted block, so nothing is counted twice.
            parent = el.find_parent(["p", "li", "tr"])
            if parent is not None and container in parent.parents:
                continue
            if el.name == "tr":
                cells = el.find_all(["td", "th"])
                text = " | ".join(c.get_text(" ", strip=True) for c in cells)
            else:
                text = el.get_text(" ", strip=True)
            text = _clean(text)
            if not text:
                continue
            links = []
            for a in el.find_all("a", href=True):
                href = a["href"].strip()
                if href.lower().startswith(_SKIP_HREF):
                    continue
                links.append(Link(anchor=a.get_text(" ", strip=True), url=urljoin(page_url, href)))
            paragraphs.append(Paragraph(index=len(paragraphs), text=text, links=links))

    if not paragraphs:
        raise ValueError(_NO_TEXT)
    return SourceArticle(title=title, paragraphs=paragraphs)
