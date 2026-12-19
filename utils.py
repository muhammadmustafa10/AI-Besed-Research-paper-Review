"""File validation, text extraction, section segmentation, citation analysis, helpers."""
from __future__ import annotations

import hashlib
import io
import re
from collections import defaultdict

import config


class ExtractionError(Exception):
    pass


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def validate_password(pw: str):
    if len(pw) < 8:
        return "Password must be at least 8 characters."
    if not (re.search(r"[A-Za-z]", pw) and re.search(r"\d", pw)):
        return "Password must contain both letters and digits."
    return None


# ------------------------------------------------------------ extraction
def validate_upload(name: str, data: bytes) -> str:
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    if ext not in ("pdf", "docx"):
        raise ExtractionError("Only PDF and DOCX files are supported.")
    if not data:
        raise ExtractionError("The uploaded file is empty.")
    if len(data) > config.MAX_FILE_MB * 1024 * 1024:
        raise ExtractionError(f"File is larger than {config.MAX_FILE_MB} MB.")
    if ext == "pdf" and b"%PDF" not in data[:1024]:
        raise ExtractionError("This file is not a valid PDF (wrong file signature).")
    if ext == "docx" and data[:2] != b"PK":
        raise ExtractionError("This file is not a valid DOCX (wrong file signature).")
    return ext


def _extract_pdf(data: bytes):
    import fitz  # PyMuPDF
    try:
        doc = fitz.open(stream=data, filetype="pdf")
    except Exception as e:
        raise ExtractionError(f"Could not open the PDF; it may be corrupted ({e}).")
    if doc.needs_pass:
        raise ExtractionError("The PDF is password-protected. Please upload an unlocked copy.")
    if doc.page_count > config.MAX_PDF_PAGES:
        raise ExtractionError(f"PDF has {doc.page_count} pages; the limit is {config.MAX_PDF_PAGES}.")
    pages = [p.get_text("text") for p in doc]
    return "\n".join(pages), doc.page_count


def _extract_docx(data: bytes):
    from docx import Document
    from docx.table import Table
    from docx.text.paragraph import Paragraph
    try:
        doc = Document(io.BytesIO(data))
    except Exception as e:
        raise ExtractionError(f"Could not open the DOCX; it may be corrupted ({e}).")
    out = []
    for child in doc.element.body.iterchildren():
        tag = child.tag.rsplit("}", 1)[-1]
        if tag == "p":
            out.append(Paragraph(child, doc).text)
        elif tag == "tbl":
            for row in Table(child, doc).rows:
                out.append(" | ".join(c.text.strip() for c in row.cells))
    return "\n".join(out), None


def extract_text(name: str, data: bytes):
    """Returns (clean_text, info). Raises ExtractionError with a user-friendly message."""
    ext = validate_upload(name, data)
    raw, pages = _extract_pdf(data) if ext == "pdf" else _extract_docx(data)
    text = raw.replace("\x00", "").replace("\r", "")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if len(text) < config.MIN_TEXT_CHARS:
        raise ExtractionError(
            "Very little text could be extracted. The file may be empty, image-only (scanned) "
            "or protected. Scanned PDFs need OCR before upload."
        )
    info = {"type": ext, "pages": pages, "words": len(text.split()), "size": len(data), "sha256": sha256(data)}
    return text, info


# ------------------------------------------------------------ segmentation
_HEADINGS = [
    ("title_abstract", r"abstract|summary|executive summary"),
    ("introduction", r"introduction|background|background of the study|background and (?:significance|motivation)"),
    ("problem_statement", r"(?:statement of the )?problem(?: statement| definition)?"),
    ("objectives", r"(?:research |study )?(?:aims? and )?objectives|aims?(?: and objectives)?|research aims?"),
    ("questions", r"research questions?|research questions and hypothes[ie]s|(?:research )?hypothes[ie]s"),
    ("literature", r"literature review|review of (?:the )?literature|related works?|theoretical (?:framework|background)|conceptual framework"),
    ("methodology", r"(?:research )?methodology|methods?|research (?:design|methods?)|materials and methods|methods and materials|proposed (?:method|methodology|approach)"),
    ("results_discussion", r"results and discussion|findings and discussion"),
    ("results", r"results?|findings|results and findings|findings and results|results and analysis|analysis and results|data analysis|experimental results"),
    ("discussion", r"discussion|discussion of (?:the )?(?:results|findings)"),
    ("conclusion_recs", r"conclusions? and recommendations|conclusions? and future (?:work|research)"),
    ("conclusion", r"conclusions?|concluding remarks|summary and conclusions?"),
    ("recommendations", r"recommendations?|future (?:work|research|directions)|limitations and future (?:work|research)"),
    ("references", r"references?|bibliography|works cited|reference list"),
    ("appendix", r"appendix(?: [a-z0-9])?|appendices"),
]
_COMBINED = {"results_discussion": ("results", "discussion"), "conclusion_recs": ("conclusion", "recommendations")}
_NUM = re.compile(r"^\s*(?:chapter\s+\w+[:.\s-]*|(?:\d+(?:\.\d+)*|[IVXivx]+)[.)]?\s+)", re.I)


def _heading_key(line: str):
    s = line.strip()
    if not s or len(s) > 70 or len(s.split()) > 8:
        return None
    if re.search(r"\.{3,}|\s\d{1,3}$", s):  # table-of-contents entries
        return None
    s = _NUM.sub("", s).strip(" :.-\u2013\u2014").lower()
    if not s:
        return None
    for key, pat in _HEADINGS:
        if re.fullmatch(pat, s):
            return key
    return None


def segment_sections(text: str):
    """Heuristic heading-based split. Returns (sections dict, info dict)."""
    buckets = defaultdict(list)
    current = "_pre"
    for line in text.split("\n"):
        s = line.strip()
        if re.fullmatch(r"\d{1,4}", s):
            continue
        key = _heading_key(s)
        if key:
            current = key
            continue
        buckets[current].append(line)
    joined = {k: "\n".join(v).strip() for k, v in buckets.items()}
    for combo, parts in _COMBINED.items():
        if joined.get(combo):
            for p in parts:
                joined[p] = (joined.get(p, "") + "\n" + joined[combo]).strip()
    pre = joined.get("_pre", "")
    abstract = joined.get("title_abstract", "")
    joined["title_abstract"] = (pre[:1500] + "\n" + abstract).strip() if abstract else pre[:3000]
    sections = {k: joined[k] for k, _ in config.SECTIONS if len(joined.get(k, "")) >= 40}
    skip = {"references", "appendix", "results_discussion", "conclusion_recs"}
    body = "\n".join(v for k, v in joined.items() if k not in skip and k != "title_abstract") + "\n" + joined.get("title_abstract", "")
    info = {"detected": list(sections), "body": body, "references": joined.get("references", "")}
    return sections, info


def chunk_text(text: str, size: int):
    chunks, cur = [], ""
    for line in text.split("\n"):
        if len(cur) + len(line) + 1 > size and cur:
            chunks.append(cur)
            cur = ""
        while len(line) > size:  # pathological very long line
            chunks.append(line[:size])
            line = line[size:]
        cur += line + "\n"
    if cur.strip():
        chunks.append(cur)
    return chunks


# ------------------------------------------------------------ citations (deterministic, no AI)
_YEAR = r"(?:19|20)\d{2}[a-z]?"
_NAME = r"[A-Z][A-Za-z'\u2019\-\u00C0-\u017F]+"
_NARRATIVE = re.compile(rf"\b({_NAME})(?:\s+et al\.?|\s+(?:and|&)\s+{_NAME})?(?:'s|\u2019s)?\s*\(({_YEAR})\)")
_PAREN = re.compile(rf"\(([^()]*?\b{_YEAR}\b[^()]*?)\)")


def _norm(name):
    return re.sub(r"[^a-z]", "", name.lower())


def _intext(body: str):
    cited = {}
    for m in _NARRATIVE.finditer(body):
        cited.setdefault((_norm(m.group(1)), m.group(2)[:4]), f"{m.group(1)} ({m.group(2)})")
    for m in _PAREN.finditer(body):
        for seg in m.group(1).split(";"):
            y = re.search(_YEAR, seg)
            if not y:
                continue
            author = re.sub(r"^\s*(?:e\.g\.,?|see|cf\.|also|e\.g\.)\s*", "", seg[:y.start()], flags=re.I)
            names = re.findall(_NAME, author)
            if names:
                cited.setdefault((_norm(names[0]), y.group()[:4]), f"{names[0]} ({y.group()})")
    return cited


def split_references(text: str):
    lines = [l.strip() for l in text.split("\n") if l.strip()]
    entries, cur = [], ""
    for l in lines:
        starts = re.match(r"^(\[\d+\]|\d+\.)\s+", l) or re.match(rf"^{_NAME},\s+(?:[A-Z]\.|[A-Z][a-z]+)", l)
        if starts and cur and re.search(r"(?:19|20)\d{2}|n\.d\.", cur):
            entries.append(cur)
            cur = l
        else:
            cur = (cur + " " + l).strip()
    if cur:
        entries.append(cur)
    return entries


def analyze_citations(body: str, refs_text: str) -> dict:
    """Rule-based consistency check. It does NOT verify that any source exists."""
    res = {"verified_against_external_source": False, "style": "unknown", "in_text_count": 0,
           "reference_count": 0, "cited_not_in_list": [], "uncited_references": [],
           "incomplete_references": [], "apa_notes": [], "notes": []}
    entries = split_references(refs_text) if refs_text else []
    res["reference_count"] = len(entries)
    if not entries:
        res["notes"].append("No reference list was detected (no 'References' heading found or it was empty).")
    numeric = re.findall(r"\[(\d+(?:\s*[,\u2013-]\s*\d+)*)\]", body)
    cited = _intext(body)
    if len(numeric) > len(cited) and numeric:
        res["style"] = "numeric"
        nums = set()
        for grp in numeric:
            for part in re.split(r"\s*,\s*", grp):
                if re.search(r"[\u2013-]", part):
                    a, b = re.split(r"\s*[\u2013-]\s*", part)[:2]
                    nums.update(range(int(a), min(int(b), int(a) + 200) + 1))
                else:
                    nums.add(int(part))
        res["in_text_count"] = len(nums)
        res["cited_not_in_list"] = [f"[{n}]" for n in sorted(nums) if n > len(entries)]
        res["uncited_references"] = [e[:120] for i, e in enumerate(entries, 1) if i not in nums]
        res["notes"].append("Numeric citation style detected; APA requires author-date citations.")
    else:
        res["style"] = "author-date" if cited else "none detected"
        res["in_text_count"] = len(cited)
        refset = {}
        for e in entries:
            m = re.match(rf"^[\[\d\].\s]*({_NAME})", e)
            y = re.search(r"((?:19|20)\d{2})[a-z]?|n\.d\.", e)
            refset[e] = (_norm(m.group(1)) if m else "", y.group(1) if y and y.group(1) else "")
        keys = set(refset.values())
        res["cited_not_in_list"] = sorted(label for k, label in cited.items() if k not in keys)
        cited_keys = set(cited)
        res["uncited_references"] = [e[:160] for e, k in refset.items() if k not in cited_keys]
        if not cited:
            res["notes"].append("No author-date in-text citations were detected.")
    for e in entries:
        problems = []
        if not re.search(r"(?:19|20)\d{2}|n\.d\.", e):
            problems.append("no year")
        elif not re.search(rf"\(\s*(?:{_YEAR}|n\.d\.)\s*\)", e):
            res["apa_notes"].append(f"Year not in APA '(Year).' form: {e[:90]}")
        if len(e) < 40:
            problems.append("very short entry (title/source likely missing)")
        if problems:
            res["incomplete_references"].append(f"{e[:120]} \u2014 {', '.join(problems)}")
    surnames = [_norm(re.match(rf"^[\[\d\].\s]*({_NAME})", e).group(1)) for e in entries if re.match(rf"^[\[\d\].\s]*({_NAME})", e)]
    if res["style"] == "author-date" and surnames != sorted(surnames):
        res["apa_notes"].append("Reference list does not appear to be in alphabetical order (APA requires it).")
    no_doi = sum(1 for e in entries if not re.search(r"doi|https?://", e, re.I))
    if entries and no_doi:
        res["apa_notes"].append(f"{no_doi} of {len(entries)} entries have no DOI/URL; APA 7 recommends one where available.")
    res["notes"].append("Matching is by first-author surname + year. This checks internal consistency only; "
                        "it does NOT confirm that any cited source actually exists.")
    return res


# ------------------------------------------------------------ review-state helpers
def accepted_items(ai_section: dict, sup: dict, sec_key: str, field: str):
    """Supervisor-accepted (possibly edited) text for one section/field."""
    out = []
    for i, original in enumerate(ai_section.get(field, [])):
        it = sup.get("items", {}).get(f"{sec_key}|{field}|{i}")
        if it and it.get("decision") == "Accept" and (it.get("text") or "").strip():
            out.append(it["text"].strip())
    return out
