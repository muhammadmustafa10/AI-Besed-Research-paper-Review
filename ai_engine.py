"""Groq-powered section-wise analysis with chunking, retries and rate-limit handling.

The paper text is only ever sent to the Groq API for analysis; it is never modified.
All output is labelled AI-generated and stored separately from the supervisor's judgment.
"""
from __future__ import annotations

import json
import re
import time
from datetime import datetime, timezone

import config
import utils

try:
    from groq import APIConnectionError, APIError, AuthenticationError, Groq, RateLimitError
except ImportError:  # pragma: no cover
    Groq = None


class AIError(Exception):
    pass


class AIAuthError(AIError):
    pass


SYSTEM = (
    "You are an experienced university research supervisor assisting a human supervisor who will make the final "
    "academic judgment. Evaluate ONLY the text provided. Be specific, constructive and concise, and point to short "
    "evidence from the text. Never invent references, data or facts. Never claim any source has been verified. If "
    "something is absent from the text, say it is missing rather than guessing. Do not give final grades. "
    "Respond with ONE valid JSON object and nothing else."
)

FOCUS = {
    "title_abstract": "Is the title precise and informative? Does the abstract cover purpose, method, key results and conclusion in a self-contained way?",
    "introduction": "Context, relevance, gap, scope, flow into the problem; is the contribution motivated?",
    "problem_statement": "Is the problem specific, significant, researchable and clearly framed?",
    "objectives": "Are objectives specific, measurable, achievable and aligned with the problem?",
    "questions": "Are questions/hypotheses clear, answerable and aligned with the objectives?",
    "literature": "Relevance, recency, critical synthesis (not just summary), theoretical grounding, identified research gap.",
    "methodology": "Design, population/sampling, data collection, instruments, analysis methods, validity/reliability, ethics, replicability.",
    "results": "Are results clearly presented, complete, correctly interpreted, and tied to the questions? Tables/figures described?",
    "discussion": "Interpretation vs. literature, explanation of findings, limitations, avoidance of over-claiming.",
    "conclusion": "Does it answer the research questions, summarise contributions and stay consistent with the results?",
    "recommendations": "Are recommendations realistic, specific and supported by the findings? Future work?",
    "references": "Reference completeness and APA 7 formatting issues visible in the text. Do not judge whether sources exist.",
}

SECTION_SCHEMA = (
    '{"strengths":[str],"weaknesses":[str],"missing":[str],"writing_issues":[str],'
    '"inconsistencies":[str],"suggestions":[str],"examples":[str]}'
)


def _client(api_key):
    if Groq is None:
        raise AIError("The 'groq' package is not installed.")
    return Groq(api_key=api_key, timeout=60.0, max_retries=0)


def _chat_json(client, model, user, retries=5, max_tokens=2200):
    last = ""
    for attempt in range(retries):
        try:
            r = client.chat.completions.create(
                model=model,
                messages=[{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}],
                temperature=0.2,
                max_tokens=max_tokens,
                response_format={"type": "json_object"},
            )
            return json.loads(r.choices[0].message.content)
        except json.JSONDecodeError as e:
            last = f"model returned invalid JSON ({e})"
        except Exception as e:  # classify below so tests can use fake clients
            name = type(e).__name__
            if name == "AuthenticationError":
                raise AIAuthError("Groq rejected the API key. Check GROQ_API_KEY in your secrets.")
            if name == "RateLimitError":
                last = "rate limit reached"
                time.sleep(min(60, 4 * 2 ** attempt))
                continue
            if name in ("APIConnectionError", "APITimeoutError", "InternalServerError"):
                last = f"network/server problem ({name})"
                time.sleep(2 * (attempt + 1))
                continue
            if name == "BadRequestError" and "json" in str(e).lower():
                last = "model could not produce JSON"
            else:
                raise AIError(f"Groq API error: {e}")
        time.sleep(1)
    raise AIError(f"Groq request failed after {retries} attempts: {last}.")


def _as_list(v):
    if isinstance(v, str):
        v = [v]
    if not isinstance(v, list):
        return []
    return [str(x).strip() for x in v if str(x).strip()][: config.MAX_ITEMS]


def _context(meta):
    return (f"Academic level: {meta.get('level','')}; Field: {meta.get('field','')}; "
            f"Department: {meta.get('department','')}; Paper title: {meta.get('title','')}.")


def analyze_section(client, model, key, text, meta):
    chunks = utils.chunk_text(text, config.CHUNK_CHARS)
    truncated = len(chunks) > config.MAX_CHUNKS_PER_SECTION
    chunks = chunks[: config.MAX_CHUNKS_PER_SECTION]
    merged = {f: [] for f in config.FIELDS}
    extra = meta.get("instructions", "").strip()
    for i, ch in enumerate(chunks, 1):
        part = f" (part {i} of {len(chunks)} of this section)" if len(chunks) > 1 else ""
        user = (
            f"{_context(meta)}\nSection under review: {config.SECTION_TITLES[key]}{part}.\n"
            f"Focus: {FOCUS[key]}\n"
            + (f"Supervisor's additional instructions: {extra}\n" if extra else "")
            + f"Return JSON exactly in this shape (each list 0-6 concise items): {SECTION_SCHEMA}\n"
            "'examples' must show a concrete improved sentence or outline based on the student's own text, "
            "framed as a suggestion.\n\n----- SECTION TEXT -----\n" + ch
        )
        data = _chat_json(client, model, user)
        for f in config.FIELDS:
            merged[f].extend(_as_list(data.get(f)))
        time.sleep(0.4)
    for f in merged:
        merged[f] = merged[f][: config.MAX_ITEMS]
    merged.update(found=True, truncated=truncated, chars=len(text))
    return merged


def assess(client, model, sections_fb, abstract, meta):
    digest = []
    for key, title in config.SECTIONS:
        fb = sections_fb.get(key, {})
        if fb.get("found") and not fb.get("error"):
            digest.append(f"[{title}] strengths: {fb['strengths'][:2]} | weaknesses: {fb['weaknesses'][:3]} | missing: {fb['missing'][:2]}")
        else:
            digest.append(f"[{title}] not detected or not analysed")
    crit = "; ".join(config.CRITERIA)
    user = (
        f"{_context(meta)}\nBased on the section digest below, give an indicative overall assessment.\n"
        f"Criteria (use these exact names): {crit}.\n"
        'Return JSON: {"overall_summary":str,"priority_actions":[str],"criteria":{"<criterion name>":{"rating":1-5 integer,"rationale":str}}}\n'
        "Ratings are INDICATIVE AI estimates only for the supervisor to adjust (1=weak, 5=strong); base each on evidence in the digest.\n\n"
        f"ABSTRACT EXCERPT:\n{abstract[:1500]}\n\nDIGEST:\n" + "\n".join(digest)
    )
    data = _chat_json(client, model, user, max_tokens=1800)
    crit_out = {}
    for name in config.CRITERIA:
        c = (data.get("criteria") or {}).get(name, {})
        try:
            r = max(1, min(5, int(c.get("rating", 3))))
        except (TypeError, ValueError):
            r = 3
        crit_out[name] = {"rating": r, "rationale": str(c.get("rationale", "")).strip()}
    return {"overall_summary": str(data.get("overall_summary", "")).strip(),
            "priority_actions": _as_list(data.get("priority_actions")), "criteria": crit_out}


def review_language(client, model, body, meta):
    chunks = utils.chunk_text(body, config.GRAMMAR_CHUNK_CHARS)
    total = len(chunks)
    if total > config.MAX_GRAMMAR_CHUNKS:  # sample evenly across the document
        step = total / config.MAX_GRAMMAR_CHUNKS
        chunks = [chunks[int(i * step)] for i in range(config.MAX_GRAMMAR_CHUNKS)]
    issues = []
    for ch in chunks:
        user = (
            f"{_context(meta)}\nFind grammar, spelling, sentence-structure, academic-style and unclear-sentence problems "
            'in the text. Return JSON: {"issues":[{"type":"grammar|spelling|sentence_structure|academic_style|unclear",'
            '"original":"exact excerpt copied verbatim, max 200 chars","suggestion":"corrected version","explanation":"short reason"}]}. '
            "At most 10 of the most important issues. Do not rewrite the whole text.\n\n----- TEXT -----\n" + ch
        )
        data = _chat_json(client, model, user, max_tokens=2000)
        flat = re.sub(r"\s+", " ", ch)
        for it in data.get("issues", []) or []:
            orig = re.sub(r"\s+", " ", str(it.get("original", ""))).strip()
            if orig and orig in flat:  # drop hallucinated quotations
                issues.append({"type": str(it.get("type", "grammar")), "original": orig,
                               "suggestion": str(it.get("suggestion", "")).strip(),
                               "explanation": str(it.get("explanation", "")).strip()})
        time.sleep(0.4)
    return issues, {"chunks_total": total, "chunks_checked": len(chunks)}


def run_full_review(text, meta, model, api_key=None, progress=None, client=None):
    """Runs the whole pipeline. `client` can be injected for testing."""
    client = client or _client(api_key)
    sections, info = utils.segment_sections(text)
    steps = len(config.SECTIONS) + 2
    done = 0

    def tick(msg):
        nonlocal done
        if progress:
            progress(min(done / steps, 1.0), msg)

    fb = {}
    for key, title in config.SECTIONS:
        tick(f"Analysing: {title}")
        done += 1
        if key == "references":
            body = info["references"] or sections.get(key, "")
            if not body:
                fb[key] = {f: [] for f in config.FIELDS}
                fb[key].update(found=False)
                continue
        elif key not in sections:
            fb[key] = {f: [] for f in config.FIELDS}
            fb[key].update(found=False)
            continue
        try:
            fb[key] = analyze_section(client, model, key, info["references"] if key == "references" else sections[key], meta)
        except AIAuthError:
            raise
        except AIError as e:
            fb[key] = {f: [] for f in config.FIELDS}
            fb[key].update(found=True, error=str(e))
    tick("Building overall assessment")
    done += 1
    try:
        assessment = assess(client, model, fb, sections.get("title_abstract", ""), meta)
    except AIAuthError:
        raise
    except AIError as e:
        assessment = {"overall_summary": "", "priority_actions": [], "criteria": {}, "error": str(e)}
    tick("Reviewing grammar and language")
    done += 1
    try:
        grammar, gcov = review_language(client, model, info["body"], meta)
    except AIAuthError:
        raise
    except AIError as e:
        grammar, gcov = [], {"error": str(e)}
    if progress:
        progress(1.0, "Analysis complete")
    return {
        "ai_generated": True,
        "sections": fb,
        "assessment": assessment,
        "grammar": grammar,
        "citations": utils.analyze_citations(info["body"], info["references"]),
        "meta": {
            "model": model,
            "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "sections_detected": info["detected"],
            "grammar_coverage": gcov,
        },
    }


def test_connection(api_key, model):
    client = _client(api_key)
    r = client.chat.completions.create(model=model, messages=[{"role": "user", "content": "Reply with: ok"}], max_tokens=5)
    return r.choices[0].message.content
