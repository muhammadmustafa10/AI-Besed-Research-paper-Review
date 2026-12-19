# ResearchReview AI

AI-assisted research-paper review for university supervisors. Built with **Python, Streamlit, Groq API**, deployed on **Streamlit Community Cloud** from **GitHub**.

## Architecture

```
Streamlit UI (app.py)
 ├─ utils.py       validation, PDF/DOCX extraction (PyMuPDF, python-docx), section segmentation, rule-based citation check
 ├─ ai_engine.py   Groq calls: section-wise prompts, chunking, retries/backoff, JSON parsing, hallucinated-quote filtering
 ├─ database.py    SQLite (users, students, projects, reviews, history, reports) - every query scoped to the supervisor
 ├─ report.py      ReportLab PDF (accepted items only)
 └─ config.py      constants + secret loading (Streamlit Secrets / env)
```

Data flow: upload → validate → extract text (original never modified) → segment into 12 sections → Groq analyses each section (chunked) → assessment + grammar review + rule-based citation check → **AI output stored immutably** → supervisor accepts / rejects / edits items, rates criteria, comments, approves → PDF report.

AI output and the supervisor's judgment live in separate database columns (`ai_json` vs `supervisor_json`).

## Honest limitations

- **Section detection is heading-based.** Papers without standard headings get "section not detected" rather than guessed content. Multi-column PDFs can extract in jumbled order; scanned PDFs need OCR first.
- **AI ratings (1-5) are indicative estimates, not grades.** Supervisors adjust them; the report shows both.
- **Citation check is internal-consistency only** (author+year matching between text and reference list). No reference is verified against Crossref/Scopus/etc., and the app never claims otherwise.
- **Grammar review samples up to 4 text blocks** on long papers (the UI states coverage). Quoted passages are checked to exist in the paper.
- **Long sections** beyond 4 chunks (~36k chars) are truncated and flagged.
- PDF reports use Latin-1 fonts; non-Latin scripts will be replaced with `?`.
- Groq free-tier rate limits can slow long papers; the engine retries with backoff and records per-section failures instead of aborting.

## Run locally

```bash
python -m venv .venv && source .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .streamlit/secrets.toml.example .streamlit/secrets.toml   # then edit: add GROQ_API_KEY
streamlit run app.py
pytest -q          # offline tests (fake Groq client)
```

Get a key at https://console.groq.com. The first account created becomes usable immediately; later accounts need `SIGNUP_CODE` (or `ALLOW_REGISTRATION = "true"`).

## Deploy: GitHub → Streamlit Community Cloud

1. `git init && git add . && git commit -m "Initial commit"` - `.gitignore` already excludes `secrets.toml`, `.env`, `data/` and `*.db`. Check `git status` shows no secrets.
2. Create a **private** GitHub repo and push.
3. At https://share.streamlit.io choose **New app** → pick the repo, branch, main file `app.py`.
4. **Advanced settings → Secrets**: paste the contents of `secrets.toml.example` with your real values.
5. Deploy.

## Production persistence (important)

Streamlit Community Cloud's local disk is **ephemeral**: the SQLite file is wiped on reboot/redeploy. For real use:

- Replace `database.py` with a hosted database (Supabase/Neon Postgres, etc.) keeping the same function signatures, and put its connection string in Secrets.
- The app stores only extracted text + metadata, not the original files. If you need originals, add object storage (S3/Supabase Storage) with access controls.
- Keep the repo private; consider access restrictions on the Streamlit app itself.

## Security notes

- Passwords hashed with scrypt + per-user salt; accounts lock for 10 minutes after 5 failed logins.
- API key only from Secrets/env; never displayed in the UI.
- Uploads validated by extension, signature, size (25 MB), page count (300) and emptiness; corrupted/encrypted files give clear errors.
- This app never uses papers for model training. Papers are sent to Groq for analysis; review Groq's data-handling terms against your institution's policy.
