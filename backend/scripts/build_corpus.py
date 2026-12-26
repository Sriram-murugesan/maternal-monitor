"""Build the RAG knowledge base from public maternal-health sources: WHO, India's NHM/MoHFW, and PubMed.

    python -m scripts.build_corpus            # download (cached) + extract + chunk -> data/corpus/*.jsonl
    python -m scripts.build_corpus --offline  # re-chunk from already-downloaded files only

Sources are listed in data/sources.json. Downloads are cached in data/raw/ (not redistributed).
Each output line is one passage: text plus publisher, title, year, page, URL and licence note, so
every answer the agent gives can cite the exact document and page.

PDF text is extracted with poppler's `pdftotext` (no code from the documents is executed).
PubMed abstracts come from NCBI E-utilities (public API, max ~3 requests/second without a key).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path

import httpx

BACKEND = Path(__file__).resolve().parents[1]
DATA = BACKEND / "data"
RAW = DATA / "raw"
CORPUS = DATA / "corpus"
UA = {"User-Agent": "Mozilla/5.0 (maternal-ai-monitor corpus builder)"}
EUTILS = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"
CHUNK_CHARS, OVERLAP = 1400, 200


# ---------------------------------------------------------------- download helpers
def _get(client: httpx.Client, url: str, tries: int = 3, **kw) -> httpx.Response:
    for attempt in range(tries):
        try:
            r = client.get(url, **kw)
            r.raise_for_status()
            return r
        except (httpx.HTTPError,) as exc:
            if attempt == tries - 1:
                raise
            print(f"    retry {attempt + 1} after {exc.__class__.__name__}")
            time.sleep(3 * (attempt + 1))
    raise RuntimeError("unreachable")


def resolve_iris(client: httpx.Client, handle: str, prefer: str | None) -> str:
    """WHO IRIS (DSpace 7): handle -> ORIGINAL bundle -> English PDF bitstream content URL."""
    j = {"Accept": "application/json"}
    item = _get(client, f"https://iris.who.int/server/api/pid/find?id={handle}", headers=j).json()
    bundles = _get(client, item["_links"]["bundles"]["href"], headers=j).json()["_embedded"]["bundles"]
    original = next(b for b in bundles if b["name"] == "ORIGINAL")
    streams = _get(client, original["_links"]["bitstreams"]["href"], headers=j).json()["_embedded"]["bitstreams"]
    pdfs = [s for s in streams if s["name"].lower().endswith(".pdf")]
    if prefer:
        pdfs = [s for s in pdfs if prefer.lower() in s["name"].lower()] or pdfs
    eng = [s for s in pdfs if re.search(r"[-_]eng", s["name"].lower())] or pdfs
    best = max(eng, key=lambda s: s["sizeBytes"])
    return best["_links"]["content"]["href"]


def download_pdf(client: httpx.Client, src: dict) -> Path:
    dest = RAW / f"{src['id']}.pdf"
    if dest.exists() and dest.stat().st_size > 10_000:
        return dest
    url = resolve_iris(client, src["iris_handle"], src.get("prefer")) if src.get("iris_handle") else src["url"]
    print(f"  downloading {src['id']} ...")
    r = _get(client, url, timeout=300)
    if not r.content.startswith(b"%PDF"):
        raise RuntimeError(f"{src['id']}: response is not a PDF ({r.headers.get('content-type')})")
    dest.write_bytes(r.content)
    return dest


# ---------------------------------------------------------------- PDF -> passages
_OBSTETRIC = re.compile(r"pregnan|maternal|antenatal|prenatal|obstetric|postpartum|postnatal|perinatal|"
                        r"gestation|eclampsia|fetal|foetal|stillbirth|childbirth|labou?r\b|midwi", re.I)
_TOC = re.compile(r"\.{6,}|…{3,}")
_REF = re.compile(r"\bet al\b|doi:|\b\d{4};\s*\d+|https?://|\((?:19|20)\d{2}\)\.|\b(?:19|20)\d{2}\s*;\s*\d", re.I)


def clean(text: str) -> str:
    text = text.replace("\u00ad", "").replace("\ufb01", "fi").replace("\ufb02", "fl")
    text = re.sub(r"(\w)-\n(\w)", r"\1\2", text)           # de-hyphenate line breaks
    lines = [ln.strip() for ln in text.splitlines()]
    lines = [ln for ln in lines if ln and not re.fullmatch(r"[\divxlc\s|\-–]+", ln, re.I)]  # page numbers
    return re.sub(r"[ \t]+", " ", "\n".join(lines))


def useful(chunk: str) -> bool:
    if len(chunk) < 250:
        return False
    if len(_TOC.findall(chunk)) >= 3:                     # table of contents
        return False
    if len(_REF.findall(chunk)) >= 5:                     # reference lists
        return False
    letters = sum(c.isalpha() for c in chunk)
    return letters / len(chunk) > 0.6                      # tables of numbers, annex grids


def heading_guess(page_text: str) -> str:
    for ln in page_text.splitlines()[:12]:
        if 6 <= len(ln) <= 90 and not ln.endswith(".") and sum(c.isalpha() for c in ln) > 5:
            if ln.isupper() or re.match(r"^(\d+(\.\d+)*|[A-Z]\.|Chapter|Section|Annex)\s", ln) or ln.istitle():
                return ln.title() if ln.isupper() else ln
    return ""


def pdf_passages(path: Path, src: dict) -> list[dict]:
    out = subprocess.run(["pdftotext", "-enc", "UTF-8", str(path), "-"], capture_output=True, timeout=300)
    pages = out.stdout.decode("utf-8", "replace").split("\f")
    skip = set(range(1, int(src.get("skip_pages", 0)) + 1))
    passages: list[dict] = []
    for pno, raw in enumerate(pages, start=1):
        if pno in skip:
            continue
        text = clean(raw)
        if len(text) < 200:
            continue
        head = heading_guess(text)
        top = " ".join(text.splitlines()[:4]).lower()
        if re.search(r"\b(bibliography|references|acknowledg|list of (contributors|abbreviations)|abbreviations)\b", top):
            continue
        flat = re.sub(r"\s*\n\s*", " ", text)
        start = 0
        while start < len(flat):
            end = min(len(flat), start + CHUNK_CHARS)
            if end < len(flat):                            # break on a sentence boundary
                cut = flat.rfind(". ", start + CHUNK_CHARS // 2, end)
                end = cut + 1 if cut > 0 else end
            chunk = flat[start:end].strip()
            if useful(chunk):
                passages.append(_passage(src, chunk, page=pno, section=f"p. {pno}" + (f" · {head}" if head else "")))
            if end >= len(flat):
                break
            nxt = max(end - OVERLAP, start + 1)
            sent = flat.find(". ", nxt, end)           # start the overlap at a sentence...
            if sent != -1:
                nxt = sent + 2
            else:                                      # ...or at least at a word boundary
                sp = flat.find(" ", nxt, end)
                nxt = sp + 1 if sp != -1 else nxt
            start = nxt
    return passages


def _passage(src: dict, text: str, page: int | None, section: str, **extra) -> dict:
    pid = hashlib.sha1(f"{src['id']}|{page}|{text[:80]}".encode()).hexdigest()[:16]
    return {
        "id": pid, "doc": src["id"], "publisher": src["publisher"], "title": src["title"],
        "year": src.get("year"), "topic": src.get("topic", ""), "section": section, "page": page,
        "url": src.get("landing") or src.get("url"), "licence": src.get("licence", ""), "text": text,
        "source": f"{src['publisher']} ({src.get('year', 'n.d.')}). {src['title']}", **extra,
    }


# ---------------------------------------------------------------- PubMed
def pubmed_passages(client: httpx.Client, query: dict, limit: int, cache: Path) -> list[dict]:
    if cache.exists():
        xml = cache.read_bytes()
    else:
        params = {"db": "pubmed", "retmode": "json", "retmax": limit, "sort": "relevance",
                  "tool": "maternal-ai-monitor", "term": query["term"]}
        ids = _get(client, f"{EUTILS}/esearch.fcgi", params=params, timeout=60).json()["esearchresult"]["idlist"]
        time.sleep(0.4)
        if not ids:
            return []
        xml = _get(client, f"{EUTILS}/efetch.fcgi", timeout=120, params={
            "db": "pubmed", "retmode": "xml", "id": ",".join(ids), "tool": "maternal-ai-monitor"}).content
        cache.write_bytes(xml)
        time.sleep(0.4)
    out = []
    for art in ET.fromstring(xml).iter("PubmedArticle"):
        pmid = art.findtext(".//PMID")
        title = "".join(art.find(".//ArticleTitle").itertext()).strip() if art.find(".//ArticleTitle") is not None else ""
        parts = []
        for ab in art.iter("AbstractText"):
            label = ab.get("Label")
            body = "".join(ab.itertext()).strip()
            parts.append(f"{label.title()}: {body}" if label else body)
        abstract = " ".join(parts)
        if len(abstract) < 300:
            continue
        # Keep only articles that are actually about pregnancy / maternal care.
        hits = len(_OBSTETRIC.findall(f"{title} {title} {abstract}"))
        if not _OBSTETRIC.search(title) and hits < 3:
            print(f"    skip off-topic PMID {pmid}: {title[:70]}")
            continue
        journal = art.findtext(".//Journal/ISOAbbreviation") or art.findtext(".//Journal/Title") or ""
        year = art.findtext(".//JournalIssue/PubDate/Year") or (art.findtext(".//JournalIssue/PubDate/MedlineDate") or "")[:4]
        types = [t.text for t in art.iter("PublicationType") if t.text]
        src = {"id": f"pubmed-{pmid}", "publisher": "PubMed", "title": title, "year": year,
               "topic": query["topic"], "url": f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/",
               "licence": "Abstract via NCBI PubMed; copyright remains with the publisher. Cite the article."}
        text = f"{title}\n{abstract}"
        for i in range(0, len(text), CHUNK_CHARS - OVERLAP):
            piece = text[i:i + CHUNK_CHARS]
            if len(piece) < 250 and i:
                break
            p = _passage(src, piece, page=None, section=f"{journal} {year} · PMID {pmid}", pmid=pmid,
                         publication_types=types[:3])
            p["source"] = f"{title} {journal}. {year}. PMID {pmid}"
            out.append(p)
    return out


# ---------------------------------------------------------------- main
def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--offline", action="store_true", help="use cached downloads only")
    ap.add_argument("--only", help="comma-separated source ids to (re)build")
    args = ap.parse_args()
    manifest = json.loads((DATA / "sources.json").read_text())
    RAW.mkdir(parents=True, exist_ok=True)
    CORPUS.mkdir(parents=True, exist_ok=True)
    only = set(args.only.split(",")) if args.only else None
    report = []
    with httpx.Client(headers=UA, follow_redirects=True, timeout=180) as client:
        for src in manifest["documents"]:
            if only and src["id"] not in only:
                continue
            try:
                path = RAW / f"{src['id']}.pdf"
                if not args.offline:
                    path = download_pdf(client, src)
                elif not path.exists():
                    print(f"  skip {src['id']} (not downloaded)")
                    continue
                passages = pdf_passages(path, src)
                _write(src["id"], passages)
                report.append((src["publisher"], src["id"], len(passages), "ok"))
                print(f"  {src['id']}: {len(passages)} passages")
            except Exception as exc:  # keep going; report at the end
                report.append((src["publisher"], src["id"], 0, f"FAILED: {exc}"[:120]))
                print(f"  {src['id']}: FAILED {exc}")
        pm = manifest["pubmed"]
        if not only or "pubmed" in only:
            all_pm: dict[str, dict] = {}
            for q in pm["queries"]:
                cache = RAW / f"pubmed-{q['id']}.xml"
                if args.offline and not cache.exists():
                    continue
                try:
                    for p in pubmed_passages(client, q, pm.get("per_query", 12), cache):
                        all_pm.setdefault(p["id"], p)
                except Exception as exc:
                    print(f"  pubmed {q['id']}: FAILED {exc}")
            _write("pubmed", list(all_pm.values()))
            report.append(("PubMed", "pubmed", len(all_pm), f"{len({p['pmid'] for p in all_pm.values()})} articles"))
            print(f"  pubmed: {len(all_pm)} passages")
    print("\nSummary:")
    for row in report:
        print("  %-8s %-34s %5d  %s" % row)
    if any(r[3].startswith("FAILED") for r in report):
        sys.exit(1)


def _write(name: str, passages: list[dict]) -> None:
    with open(CORPUS / f"{name}.jsonl", "w", encoding="utf-8") as fh:
        for p in passages:
            fh.write(json.dumps(p, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    main()
