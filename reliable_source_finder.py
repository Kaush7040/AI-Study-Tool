#!/usr/bin/env python3
"""
PDF Research Downloader
Uses Groq API to find reliable PDF sources on any topic and downloads them.

Requirements:
    pip install groq requests beautifulsoup4

Usage:
    python pdf_researcher.py "machine learning"
    python pdf_researcher.py "climate change" --max 5 --output ./papers
"""
from dotenv import load_dotenv
import os
import sys
import re
import json
import time
import argparse
import requests
from pathlib import Path
from urllib.parse import quote_plus

try:
    from groq import Groq
except ImportError:
    print("Error: groq package not installed. Run: pip install groq")
    sys.exit(1)

try:
    from bs4 import BeautifulSoup
except ImportError:
    print("Error: beautifulsoup4 not installed. Run: pip install beautifulsoup4")
    sys.exit(1)


# ── Config ────────────────────────────────────────────────────────────────────
load_dotenv()

GROQ_MODEL = "llama-3.3-70b-versatile"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    )
}

TRUSTED_DOMAINS = [
    "arxiv.org", "pubmed.ncbi.nlm.nih.gov", "ncbi.nlm.nih.gov",
    "scholar.google.com", "semanticscholar.org", "researchgate.net",
    "core.ac.uk", "eric.ed.gov", "ssrn.com", "jstor.org",
    "nature.com", "science.org", "springer.com", "wiley.com",
    "tandfonline.com", "sagepub.com", "nih.gov", "who.int",
    "worldbank.org", "imf.org", "un.org", "europa.eu",
    "acm.org", "ieee.org", "plos.org", "mdpi.com",
    "frontiersin.org", "bmj.com", "thelancet.com",
    "papers.ssrn.com", "openreview.net", "hal.science",
]


# ── Helpers ───────────────────────────────────────────────────────────────────

def log(msg, level="info"):
    icons = {"info": "·", "ok": "✔", "warn": "⚠", "err": "✖", "step": "▶"}
    print(f"  [{icons.get(level, '·')}] {msg}")


def is_trusted(url):
    return any(domain in url for domain in TRUSTED_DOMAINS)


# ── Web search ────────────────────────────────────────────────────────────────

def search_semantic_scholar(query, session):
    urls = []
    try:
        resp = session.get(
            "https://api.semanticscholar.org/graph/v1/paper/search",
            params={"query": query, "limit": 10, "fields": "title,openAccessPdf,url"},
            timeout=10,
        )
        if resp.status_code == 200:
            for paper in resp.json().get("data", []):
                pdf_info = paper.get("openAccessPdf")
                if pdf_info and pdf_info.get("url"):
                    url = pdf_info["url"]
                    if url not in urls:
                        urls.append(url)
                        log(f"Semantic Scholar: {paper.get('title', url)[:65]}", "ok")
    except Exception as e:
        log(f"Semantic Scholar error: {e}", "warn")
    return urls


def search_arxiv(query, session):
    urls = []
    try:
        resp = session.get(
            "https://export.arxiv.org/api/query",
            params={"search_query": f"all:{query}", "max_results": 10},
            timeout=10,
        )
        if resp.status_code == 200:
            soup = BeautifulSoup(resp.text, "xml")
            for entry in soup.find_all("entry"):
                for link in entry.find_all("link"):
                    if link.get("type") == "application/pdf":
                        url = link.get("href", "")
                        if url and url not in urls:
                            urls.append(url)
                            title = entry.find("title")
                            log(f"arXiv: {title.text.strip()[:65] if title else url}", "ok")
    except Exception as e:
        log(f"arXiv error: {e}", "warn")
    return urls


def search_google(query, session):
    urls = []
    search_q = f"{query} filetype:pdf"
    try:
        resp = session.get(
            "https://www.google.com/search",
            params={"q": search_q, "num": 10},
            timeout=10,
        )
        if resp.status_code == 200:
            soup = BeautifulSoup(resp.text, "html.parser")
            for a in soup.find_all("a", href=True):
                href = a["href"]
                if href.startswith("/url?q="):
                    href = href[7:].split("&")[0]
                if href.startswith("http") and (
                    href.lower().endswith(".pdf") or is_trusted(href)
                ):
                    if href not in urls:
                        urls.append(href)
        time.sleep(1)
    except Exception as e:
        log(f"Google search error: {e}", "warn")
    return urls


def search_core(query, session):
    """Search CORE.ac.uk open access repository."""
    urls = []
    try:
        resp = session.get(
            "https://api.core.ac.uk/v3/search/works",
            params={"q": query, "limit": 10, "scroll": "false"},
            headers={**HEADERS, "Authorization": ""},
            timeout=10,
        )
        if resp.status_code == 200:
            for item in resp.json().get("results", []):
                url = item.get("downloadUrl") or item.get("sourceFulltextUrls", [None])[0]
                if url and url not in urls:
                    urls.append(url)
                    log(f"CORE: {item.get('title', url)[:65]}", "ok")
    except Exception as e:
        log(f"CORE error: {e}", "warn")
    return urls


def find_pdf_urls(query, session):
    log(f"Searching for PDFs about: '{query}'", "step")
    all_urls = []

    for urls in [
        search_arxiv(query, session),
        search_semantic_scholar(query, session),
        search_google(query, session),
        search_core(query, session),
    ]:
        for u in urls:
            if u not in all_urls:
                all_urls.append(u)

    log(f"Found {len(all_urls)} candidate URLs total", "info")
    return all_urls


# ── Groq ──────────────────────────────────────────────────────────────────────

def groq_generate_search_terms(client, query):
    log("Generating optimized search terms with Groq...", "step")
    prompt = (
        f'Generate 3 specific search queries to find high-quality academic/official PDF documents about: "{query}"\n'
        "Focus on queries that return results from arXiv, PubMed, WHO, government agencies, or top journals.\n"
        'Respond ONLY with a JSON array of 3 strings, no other text:\n["query 1", "query 2", "query 3"]'
    )
    try:
        resp = client.chat.completions.create(
            model=GROQ_MODEL,
            messages=[{"role": "user", "content": prompt}],
            temperature=0.3,
            max_tokens=200,
        )
        content = resp.choices[0].message.content.strip()
        match = re.search(r'\[.*\]', content, re.DOTALL)
        if match:
            terms = json.loads(match.group())
            log(f"Search terms: {terms}", "info")
            return terms
    except Exception as e:
        log(f"Could not generate search terms: {e}", "warn")
    return [query]


def groq_filter_urls(client, query, urls, max_results):
    log("Asking Groq to evaluate and rank sources...", "step")
    url_list = "\n".join(f"{i+1}. {u}" for i, u in enumerate(urls[:40]))
    prompt = (
        f'You are a research expert. The user wants the SINGLE BEST PDF about: "{query}"\n\n'
        f"Here are candidate URLs:\n{url_list}\n\n"
        "Pick ONLY ONE URL that is:\n"
        "- Most relevant to the topic\n"
        "- High-quality (academic, government, journal)\n"
        "- A direct PDF link\n\n"
        "Respond ONLY with JSON:\n"
        '{"url": "https://...", "reason": "brief reason", "source_type": "academic"}'
    )
    try:
        resp = client.chat.completions.create(
            model=GROQ_MODEL,
            messages=[{"role": "user", "content": prompt}],
            temperature=0.1,
            max_tokens=2000,
        )
        content = resp.choices[0].message.content.strip()
        match = re.search(r'\{.*\}', content, re.DOTALL)
        if match:
            result = json.loads(match.group())
            return [result]  # wrap in list for compatibility
    except Exception as e:
        log(f"Groq filtering error: {e}", "warn")

    # Fallback: trusted domains only
    return [{"url": u, "reason": "trusted domain", "source_type": "academic"}
            for u in urls if is_trusted(u)][:max_results]


# ── Downloader ────────────────────────────────────────────────────────────────

def sanitize_filename(url, index):
    name = url.split("/")[-1].split("?")[0]
    if not name.lower().endswith(".pdf"):
        name += ".pdf"
    name = re.sub(r'[^\w\-_.]', '_', name)
    if len(name) < 6:
        name = f"paper_{index+1}.pdf"
    return name


def download_pdf(url, dest, index, session):
    filename = sanitize_filename(url, index)
    filepath = dest / filename

    if filepath.exists():
        log(f"Already exists: {filename}", "warn")
        return True

    try:
        resp = session.get(url, timeout=30, stream=True, allow_redirects=True)
        if resp.status_code != 200:
            log(f"HTTP {resp.status_code}: {url[:70]}", "err")
            return False

        content_type = resp.headers.get("Content-Type", "")
        chunks = []
        for chunk in resp.iter_content(chunk_size=8192):
            chunks.append(chunk)

        data = b"".join(chunks)
        if not data[:4] == b"%PDF" and "pdf" not in content_type.lower():
            log(f"Not a PDF: {url[:70]}", "warn")
            return False

        filepath.write_bytes(data)
        size_kb = filepath.stat().st_size / 1024
        if size_kb < 5:
            log(f"Too small ({size_kb:.1f} KB), skipping: {filename}", "warn")
            filepath.unlink()
            return False

        log(f"Downloaded ({size_kb:.0f} KB): {filename}", "ok")
        return True

    except Exception as e:
        log(f"Download failed ({e}): {url[:70]}", "err")
        if filepath.exists():
            filepath.unlink()
        return False


# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(
        description="Search and download reliable PDFs on any topic using Groq AI"
    )
    parser.add_argument("query", help="Topic to search for")
    parser.add_argument("--max", type=int, default=1, help="Max PDFs to download")
    parser.add_argument("--output", default="./downloaded_pdfs", help="Output directory")
    parser.add_argument("--api-key", help="Groq API key (or set GROQ_API_KEY env var)")
    args = parser.parse_args()

    print()
    print("=" * 58)
    print("  PDF RESEARCH DOWNLOADER  —  powered by Groq AI")
    print("=" * 58)
    print(f"  Topic   : {args.query}")
    print(f"  Max PDFs: {args.max}")
    print(f"  Output  : {args.output}")
    print("=" * 58)
    print()

    api_key = os.getenv("GROQ_API_KEY")
    if not api_key:
        print("Error: Groq API key required.")
        print("  Set env var:  export GROQ_API_KEY=your_key")
        print("  Or use flag:  --api-key your_key")
        sys.exit(1)

    client = Groq(api_key=api_key)
    session = requests.Session()
    session.headers.update(HEADERS)

    output_dir = Path(args.output)
    output_dir.mkdir(parents=True, exist_ok=True)

    # 1. Generate optimized search terms
    search_terms = groq_generate_search_terms(client, args.query)
    print()

    # 2. Search for PDFs
    all_urls = []
    for term in search_terms:
        for url in find_pdf_urls(term, session):
            if url not in all_urls:
                all_urls.append(url)
    print()

    if not all_urls:
        log("No PDF URLs found. Try a different query.", "err")
        sys.exit(1)

    # 3. Groq filters and ranks
    selected = groq_filter_urls(client, args.query, all_urls, args.max)
    print()

    if not selected:
        log("No reliable sources found.", "err")
        sys.exit(1)

    # 4. Download
    log(f"Downloading up to {min(len(selected), args.max)} PDFs...", "step")
    print()

    downloaded = 0
    for i, item in enumerate(selected):
        url = item.get("url", "")
        if download_pdf(url, output_dir, i, session):
            downloaded += 1
            break  # stop after first success
        reason = item.get("reason", "")
        source_type = item.get("source_type", "unknown")
        print(f"  [{i+1}] [{source_type}] {reason}")
        print(f"       {url[:80]}{'...' if len(url) > 80 else ''}")
        if download_pdf(url, output_dir, i, session):
            downloaded += 1
        time.sleep(0.5)
        print()

    print("=" * 58)
    print(f"  Done! {downloaded} PDF(s) saved to: {output_dir.resolve()}")
    print("=" * 58)
    print()


# ── Public API (importable) ───────────────────────────────────────────────────

def find_and_download_pdf(query, output_dir, progress_cb=None):
    """
    Find and download the single best PDF for `query` into `output_dir`.

    Parameters
    ----------
    query       : str   — topic / search string
    output_dir  : str   — destination folder (created if absent)
    progress_cb : callable(str) | None — receives live status messages

    Returns
    -------
    (str, str, str) | (None, None, None)
        Tuple of (absolute_pdf_path, source_url, source_type).
        All three are None on failure.
    """

    def _log(msg):
        if progress_cb:
            progress_cb(msg)

    api_key = os.getenv("GROQ_API_KEY")
    if not api_key:
        _log("ERROR: GROQ_API_KEY not set in environment.")
        return None, None, None

    groq_client = Groq(api_key=api_key)
    session = requests.Session()
    session.headers.update(HEADERS)

    dest = Path(output_dir)
    dest.mkdir(parents=True, exist_ok=True)

    # 1. Generate optimised search terms
    _log("Generating optimised search terms...")
    search_terms = groq_generate_search_terms(groq_client, query)

    # 2. Collect candidate URLs
    _log("Searching academic sources for PDFs...")
    all_urls = []
    for term in search_terms:
        for url in find_pdf_urls(term, session):
            if url not in all_urls:
                all_urls.append(url)

    if not all_urls:
        _log("No PDF URLs found. Try a different query.")
        return None, None, None

    _log(f"Found {len(all_urls)} candidate URLs. Ranking with AI...")

    # 3. Let Groq pick the best one
    selected = groq_filter_urls(groq_client, query, all_urls, 1)
    if not selected:
        _log("No reliable source identified.")
        return None, None, None

    # 4. Download
    _log("Downloading best match...")
    for i, item in enumerate(selected):
        url         = item.get("url", "")
        source_type = item.get("source_type", "unknown")
        if not url:
            continue
        filename = sanitize_filename(url, i)
        filepath = dest / filename
        if download_pdf(url, dest, i, session):
            _log(f"Download complete: {filename}")
            return str(filepath.resolve()), url, source_type
        _log(f"Download failed for: {url[:70]}")

    _log("All download attempts failed.")
    return None, None, None


if __name__ == "__main__":
    main()