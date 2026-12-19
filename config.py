"""Central configuration. Secrets come from Streamlit Secrets or environment variables only."""
import os
from pathlib import Path

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:  # pragma: no cover
    pass

BASE_DIR = Path(__file__).resolve().parent


def get_secret(name, default=None):
    """Read from st.secrets first, then environment. Never hardcode keys."""
    try:
        import streamlit as st
        if name in st.secrets:
            return st.secrets[name]
    except Exception:
        pass
    return os.getenv(name, default)


APP_NAME = "ResearchReview AI"
DB_PATH = get_secret("DB_PATH", str(BASE_DIR / "data" / "reviewer.db"))

# Groq (check https://console.groq.com/docs/models for currently available models)
MODELS = ["llama-3.3-70b-versatile", "llama-3.1-8b-instant"]
DEFAULT_MODEL = get_secret("GROQ_MODEL", MODELS[0])

# Limits
MAX_FILE_MB = 25
MAX_PDF_PAGES = 300
MIN_TEXT_CHARS = 800
CHUNK_CHARS = 9000          # chars per AI request for a section
MAX_CHUNKS_PER_SECTION = 4  # longer sections are truncated (and flagged)
GRAMMAR_CHUNK_CHARS = 5000
MAX_GRAMMAR_CHUNKS = 4
MAX_ITEMS = 8               # max items kept per feedback list

# Account security
MAX_FAILED_LOGINS = 5
LOCKOUT_MINUTES = 10

LEVELS = ["BS", "MS", "PhD"]

SECTIONS = [
    ("title_abstract", "Title and Abstract"),
    ("introduction", "Introduction"),
    ("problem_statement", "Problem Statement"),
    ("objectives", "Research Objectives"),
    ("questions", "Research Questions"),
    ("literature", "Literature Review"),
    ("methodology", "Research Methodology"),
    ("results", "Results and Findings"),
    ("discussion", "Discussion"),
    ("conclusion", "Conclusion"),
    ("recommendations", "Recommendations"),
    ("references", "References and Citations"),
]
SECTION_TITLES = dict(SECTIONS)

FIELDS = {
    "strengths": "Strengths",
    "weaknesses": "Weaknesses",
    "missing": "Missing information",
    "writing_issues": "Academic writing issues",
    "inconsistencies": "Logical inconsistencies",
    "suggestions": "Suggestions for improvement",
    "examples": "Examples of possible improvements",
}

CRITERIA = {
    "Research clarity": "Are the topic, problem, aims and contribution clearly stated and easy to follow?",
    "Academic writing quality": "Tone, precision, structure, grammar and flow appropriate for the academic level.",
    "Methodology completeness": "Are design, data, sampling, tools, procedures and validity/reliability described well enough to replicate?",
    "Literature review quality": "Breadth, relevance, critical synthesis, and identification of a research gap.",
    "Logical consistency": "Do problem, objectives, questions, methods, results and conclusions align with each other?",
    "Citation and reference formatting": "Consistency of in-text citations and reference list; completeness; APA style.",
}

DECISIONS = [
    "Not decided",
    "Accepted",
    "Minor revisions required",
    "Major revisions required",
    "Not acceptable in current form",
]
