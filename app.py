"""ResearchReview AI - Streamlit app for supervisors. Run: streamlit run app.py"""
import hashlib

import pandas as pd
import streamlit as st

import ai_engine
import config
import database as db
import report
import utils

st.set_page_config(page_title=config.APP_NAME, page_icon="🎓", layout="wide")
st.markdown("""
<style>
.block-container{padding-top:1.6rem;max-width:1200px}
h1,h2,h3{color:#1f4e79}
.card{background:#f3f6fa;border:1px solid #dbe4ee;border-radius:12px;padding:14px 18px}
.badge{display:inline-block;padding:2px 10px;border-radius:999px;font-size:.78rem;font-weight:600}
.b-pending{background:#fff3cd;color:#7a5b00}.b-ai{background:#dbeafe;color:#1e40af}
.b-rev{background:#fde68a;color:#78350f}.b-done{background:#d1fae5;color:#065f46}
.aibox{border-left:4px solid #1f4e79;background:#f3f6fa;padding:8px 14px;border-radius:6px;font-size:.9rem}
</style>""", unsafe_allow_html=True)


@st.cache_resource
def _init():
    db.init_db()
    return True


_init()

PAGES = ["Dashboard", "Upload Research Paper", "AI Paper Review", "Research Projects",
         "Review History", "Generate Reports", "Settings"]
BADGE = {"Pending": "b-pending", "AI analyzed": "b-ai", "In review": "b-rev", "Reviewed": "b-done"}


def badge(status):
    return f'<span class="badge {BADGE.get(status, "b-pending")}">{status}</span>'


def goto(page, pid=None):
    st.session_state["nav"] = page
    if pid is not None:
        st.session_state["pid"] = pid


def api_key():
    return config.get_secret("GROQ_API_KEY")


def model():
    return st.session_state.get("model", config.DEFAULT_MODEL)


def plabel(p):
    return f"#{p['id']} · {p['student_name']} — {p['title'][:60]}"


# ============================================================ auth
def auth_view():
    st.title("🎓 " + config.APP_NAME)
    st.caption("AI-assisted academic review for university supervisors. Sign in to continue.")
    t1, t2 = st.tabs(["Sign in", "Create supervisor account"])
    with t1:
        with st.form("login"):
            u = st.text_input("Username")
            p = st.text_input("Password", type="password")
            go = st.form_submit_button("Sign in", type="primary")
        if go:
            user, msg = db.authenticate(u, p)
            if user:
                st.session_state["user"] = user
                st.rerun()
            st.error(msg)
    with t2:
        first = db.count_users() == 0
        code = config.get_secret("SIGNUP_CODE")
        open_reg = str(config.get_secret("ALLOW_REGISTRATION", "false")).lower() == "true"
        if first:
            st.info("No accounts exist yet. The first account can be created freely.")
        elif not (code or open_reg):
            st.warning("Registration is closed. Ask the administrator to set SIGNUP_CODE or ALLOW_REGISTRATION.")
        if first or code or open_reg:
            with st.form("register"):
                name = st.text_input("Full name")
                un = st.text_input("Username")
                pw = st.text_input("Password (min 8 chars, letters + digits)", type="password")
                pw2 = st.text_input("Confirm password", type="password")
                sc = st.text_input("Signup code", type="password") if (code and not first) else ""
                go = st.form_submit_button("Create account")
            if go:
                err = None
                if not name.strip() or not un.strip():
                    err = "Name and username are required."
                elif pw != pw2:
                    err = "Passwords do not match."
                elif utils.validate_password(pw):
                    err = utils.validate_password(pw)
                elif code and not first and sc != str(code):
                    err = "Invalid signup code."
                if err:
                    st.error(err)
                else:
                    try:
                        db.create_user(un, name, pw)
                        st.success("Account created. You can now sign in.")
                    except ValueError as e:
                        st.error(str(e))


# ============================================================ dashboard
def page_dashboard(uid):
    st.title("Supervisor Dashboard")
    s = db.stats(uid)
    c = st.columns(4)
    for col, (label, val) in zip(c, [("Total research papers", s["total"]), ("Reviewed papers", s["reviewed"]),
                                     ("Pending reviews", s["pending"]), ("AI-analysed, awaiting approval", s["ai_done"])]):
        col.markdown(f'<div class="card"><div style="font-size:.85rem;color:#556">{label}</div>'
                     f'<div style="font-size:2rem;font-weight:700;color:#1f4e79">{val}</div></div>', unsafe_allow_html=True)
    st.subheader("Recent research projects")
    projs = db.list_projects(uid)[:8]
    if not projs:
        st.info("No papers yet. Use **Upload Research Paper** to add the first one.")
    for p in projs:
        a, b, d = st.columns([6, 2, 2])
        a.markdown(f"**{p['title']}**  \n{p['student_name']} · {p['department']} · {p['academic_level']}")
        b.markdown(badge(p["status"]), unsafe_allow_html=True)
        d.button("Open review", key=f"dash_{p['id']}", on_click=goto, args=("AI Paper Review", p["id"]))
    st.subheader("Recent activity")
    h = db.list_history(uid, 8)
    if h:
        st.dataframe(pd.DataFrame(h)[["created_at", "action", "student", "title", "detail"]], hide_index=True, width="stretch")


# ============================================================ upload
def page_upload(uid):
    st.title("Upload Research Paper")
    with st.form("upload", clear_on_submit=False):
        c1, c2 = st.columns(2)
        student = c1.text_input("Student name *")
        title = c2.text_input("Research title *")
        dept = c1.text_input("Department *")
        level = c2.selectbox("Academic level *", config.LEVELS)
        field = c1.text_input("Research field")
        f = c2.file_uploader("Research paper (PDF or DOCX) *", type=["pdf", "docx"])
        instr = st.text_area("Additional instructions for the AI review (optional)",
                             placeholder="e.g. Focus on whether the sampling strategy is justified; the university uses APA 7.")
        go = st.form_submit_button("Upload and extract text", type="primary")
    if not go:
        return
    if not (student.strip() and title.strip() and dept.strip() and f):
        st.error("Please fill all required fields and choose a file.")
        return
    data = f.getvalue()
    try:
        with st.spinner("Validating and extracting text..."):
            text, info = utils.extract_text(f.name, data)
    except utils.ExtractionError as e:
        st.error(str(e))
        return
    dup = db.find_duplicate(uid, info["sha256"])
    if dup:
        st.warning(f"This exact file was already uploaded as project #{dup['id']} ({dup['title']}). A new entry was still created.")
    info.update(name=f.name)
    pid = db.create_project(uid, student.strip(), dept.strip(), level, title.strip(), field.strip(), instr.strip(), info, text)
    sections, _ = utils.segment_sections(text)
    st.success(f"Uploaded: {info['words']:,} words" + (f", {info['pages']} pages" if info["pages"] else "") + ".")
    if len(sections) < 4:
        st.warning("Few section headings were detected automatically, so section-level analysis may be limited. "
                   "Papers with standard headings (Introduction, Methodology, Results, ...) work best.")
    else:
        st.caption("Detected sections: " + ", ".join(config.SECTION_TITLES[k] for k in sections))
    st.caption("The original file is not modified and is not stored; only the extracted text is kept in the database.")
    st.button("Go to AI review →", on_click=goto, args=("AI Paper Review", pid), type="primary")


# ============================================================ review
def _pick_project(uid):
    projs = db.list_projects(uid)
    if not projs:
        st.info("No papers uploaded yet.")
        return None
    ids = [p["id"] for p in projs]
    cur = st.session_state.get("pid")
    idx = ids.index(cur) if cur in ids else 0
    sel = st.selectbox("Select paper", projs, index=idx, format_func=plabel)
    st.session_state["pid"] = sel["id"]
    return sel


def run_analysis(uid, p):
    key = api_key()
    if not key:
        st.error("GROQ_API_KEY is not configured. Add it to Streamlit Secrets (see README).")
        return
    meta = {"title": p["title"], "level": p["academic_level"], "field": p["research_field"],
            "department": p["department"], "instructions": p["instructions"] or ""}
    bar = st.progress(0.0, text="Starting...")
    try:
        ai = ai_engine.run_full_review(p["paper_text"], meta, model(), key, progress=lambda f, m: bar.progress(f, text=m))
    except ai_engine.AIError as e:
        bar.empty()
        st.error(str(e))
        return
    db.save_ai_review(uid, p["id"], ai)
    for k in [k for k in st.session_state if k.startswith((f"d_{p['id']}_", f"t_{p['id']}_", f"c_{p['id']}_"))]:
        del st.session_state[k]
    st.rerun()


def collect_state(pid, ai, saved):
    items = {}

    def grab(key, original):
        s = saved.get("items", {}).get(key, {})
        items[key] = {"decision": st.session_state.get(f"d_{pid}_{key}", s.get("decision", "Pending")),
                      "text": st.session_state.get(f"t_{pid}_{key}", s.get("text", original)), "original": original}

    for sk, _ in config.SECTIONS:
        fb = ai["sections"].get(sk, {})
        for f in config.FIELDS:
            for i, txt in enumerate(fb.get(f, [])):
                grab(f"{sk}|{f}|{i}", txt)
    for i, g in enumerate(ai.get("grammar", [])):
        grab(f"grammar|{i}", g["suggestion"])
    ac = ai.get("assessment", {}).get("criteria", {})
    return {
        "items": items,
        "section_comments": {sk: st.session_state.get(f"c_{pid}_{sk}", saved.get("section_comments", {}).get(sk, ""))
                             for sk, _ in config.SECTIONS},
        "criteria": {n: st.session_state.get(f"s_{pid}_{n}", saved.get("criteria", {}).get(n, ac.get(n, {}).get("rating", 3)))
                     for n in config.CRITERIA},
        "overall_comment": st.session_state.get(f"o_{pid}", saved.get("overall_comment", "")),
        "final_decision": st.session_state.get(f"fd_{pid}", saved.get("final_decision", "Not decided")),
    }


def item_widget(pid, key, text, saved, height=75):
    s = saved.get("items", {}).get(key, {})
    c1, c2 = st.columns([5, 2])
    c1.text_area("item", value=s.get("text", text), key=f"t_{pid}_{key}", height=height, label_visibility="collapsed")
    opts = ["Pending", "Accept", "Reject"]
    c2.radio("decision", opts, index=opts.index(s.get("decision", "Pending")), key=f"d_{pid}_{key}",
             horizontal=True, label_visibility="collapsed")


def page_review(uid):
    st.title("AI Paper Review")
    p = _pick_project(uid)
    if not p:
        return
    rv = db.get_review(uid, p["id"])
    st.markdown(f"**{p['title']}** — {p['student_name']} · {p['academic_level']} · {p['research_field'] or 'n/a'} &nbsp; {badge(p['status'])}",
                unsafe_allow_html=True)
    if not rv or not rv["ai"]:
        st.info(f"{p['word_count']:,} words extracted. Analysis runs section by section using Groq ({model()}). "
                "This can take a few minutes for long papers.")
        if st.button("Run AI analysis", type="primary"):
            run_analysis(uid, p)
        return
    ai, saved, pid = rv["ai"], rv["supervisor"], p["id"]
    approved = rv["status"] == "Approved"
    st.markdown('<div class="aibox"><b>AI-generated content.</b> Everything below was produced by an AI model and may contain errors. '
                'It is kept separate from your judgment: accept, reject or edit each item. Only accepted items go into the report.</div>',
                unsafe_allow_html=True)
    if approved:
        st.success(f"Review approved on {rv['approved_at']}. You can still edit and re-save (this reopens it as a draft).")
    with st.expander("Re-run AI analysis"):
        st.warning("Re-running replaces the AI output and clears your accept/reject decisions for this paper.")
        if st.button("Re-run analysis"):
            run_analysis(uid, p)

    tabs = st.tabs(["Assessment", "Section feedback", "Grammar & language", "Citations", "Final decision"])
    a = ai.get("assessment", {})
    with tabs[0]:
        if a.get("error"):
            st.error("Overall assessment failed: " + a["error"])
        st.markdown("##### AI summary")
        st.write(a.get("overall_summary") or "—")
        if a.get("priority_actions"):
            st.markdown("**Priority actions suggested by AI**")
            for x in a["priority_actions"]:
                st.markdown(f"- {x}")
        st.markdown("##### Quality criteria — AI estimate vs. your rating")
        st.caption("AI ratings are indicative estimates (1 = weak, 5 = strong), not grades. Adjust each slider to your own judgment.")
        for n, desc in config.CRITERIA.items():
            c = a.get("criteria", {}).get(n, {})
            col1, col2 = st.columns([3, 2])
            col1.markdown(f"**{n}** — AI: {c.get('rating', '–')}/5  \n<span style='font-size:.85rem;color:#556'>{desc}</span>  \n"
                          f"<span style='font-size:.85rem'>{c.get('rationale', '')}</span>", unsafe_allow_html=True)
            col2.slider(n, 1, 5, int(saved.get("criteria", {}).get(n, c.get("rating", 3))), key=f"s_{pid}_{n}", label_visibility="collapsed")
        m = ai.get("meta", {})
        st.caption(f"Model: {m.get('model')} · generated {m.get('generated_at')}")

    with tabs[1]:
        for sk, title in config.SECTIONS:
            fb = ai["sections"].get(sk, {})
            icon = "✅" if fb.get("found") and not fb.get("error") else ("⚠️" if fb.get("error") else "➖")
            with st.expander(f"{icon} {title}"):
                if not fb.get("found"):
                    st.warning("Section heading not detected in the document, so it was not analysed. "
                               "The content may be missing or under a non-standard heading — check the paper.")
                if fb.get("error"):
                    st.error("AI analysis failed for this section: " + fb["error"])
                if fb.get("truncated"):
                    st.info("This section was very long; only the first part was analysed.")
                for f, label in config.FIELDS.items():
                    its = fb.get(f, [])
                    if its:
                        st.markdown(f"**{label}**")
                        for i, t in enumerate(its):
                            item_widget(pid, f"{sk}|{f}|{i}", t, saved)
                st.text_area("Your comment on this section", value=saved.get("section_comments", {}).get(sk, ""),
                             key=f"c_{pid}_{sk}", height=70)

    with tabs[2]:
        cov = ai["meta"].get("grammar_coverage", {})
        if cov.get("chunks_total"):
            st.caption(f"Checked {cov['chunks_checked']} of {cov['chunks_total']} text blocks (long papers are sampled). "
                       "Quoted passages were verified to exist in the paper. Your original document is never changed.")
        if cov.get("error"):
            st.error("Language review failed: " + cov["error"])
        if not ai.get("grammar"):
            st.write("No issues reported.")
        for i, g in enumerate(ai.get("grammar", [])):
            st.markdown(f"**{g['type'].replace('_', ' ').title()}** — original: _{g['original']}_")
            if g.get("explanation"):
                st.caption(g["explanation"])
            item_widget(pid, f"grammar|{i}", g["suggestion"], saved, height=70)

    with tabs[3]:
        c = ai.get("citations", {})
        st.caption("Rule-based consistency check (no AI, no external lookup). It does **not** verify that any source exists.")
        k = st.columns(3)
        k[0].metric("Citation style", c.get("style", "–"))
        k[1].metric("In-text citations", c.get("in_text_count", 0))
        k[2].metric("Reference entries", c.get("reference_count", 0))
        for label, key in [("Cited in text but missing from reference list", "cited_not_in_list"),
                           ("Reference entries never cited in the text", "uncited_references"),
                           ("Possibly incomplete references", "incomplete_references"),
                           ("APA formatting notes", "apa_notes"), ("Notes", "notes")]:
            if c.get(key):
                st.markdown(f"**{label}** ({len(c[key])})")
                for x in c[key][:40]:
                    st.markdown(f"- {x}")
        refs_fb = ai["sections"].get("references", {})
        if refs_fb.get("suggestions"):
            st.info("AI APA-formatting suggestions are in the *References and Citations* section of the Section feedback tab.")

    with tabs[4]:
        st.text_area("Overall supervisor comments", value=saved.get("overall_comment", ""), key=f"o_{pid}", height=150)
        d = saved.get("final_decision", "Not decided")
        st.selectbox("Final decision", config.DECISIONS, index=config.DECISIONS.index(d) if d in config.DECISIONS else 0, key=f"fd_{pid}")
        b1, b2, b3 = st.columns(3)
        if b1.button("💾 Save draft"):
            db.save_supervisor_review(uid, pid, collect_state(pid, ai, saved))
            st.success("Draft saved.")
        if b2.button("✅ Approve final review", type="primary"):
            cur = collect_state(pid, ai, saved)
            if cur["final_decision"] == "Not decided":
                st.error("Choose a final decision before approving.")
            else:
                db.save_supervisor_review(uid, pid, cur, approve=True)
                st.success("Review approved and saved to history.")
                st.rerun()
        if b3.button("📄 Prepare PDF report"):
            cur = collect_state(pid, ai, saved)
            pdf = report.build_report(p, ai, cur, st.session_state["user"]["full_name"], approved)
            st.session_state["pdf"] = (pid, pdf)
            db.log_report(uid, pid, f"review_{pid}.pdf", "Approved" if approved else "Draft", hashlib.sha256(pdf).hexdigest())
        if st.session_state.get("pdf", (None,))[0] == pid:
            st.download_button("⬇ Download PDF report", st.session_state["pdf"][1], file_name=f"review_{pid}.pdf", mime="application/pdf")


# ============================================================ other pages
def page_projects(uid):
    st.title("Research Projects")
    projs = db.list_projects(uid)
    if not projs:
        st.info("No projects yet.")
        return
    df = pd.DataFrame([{"ID": p["id"], "Student": p["student_name"], "Title": p["title"], "Dept": p["department"],
                        "Level": p["academic_level"], "Field": p["research_field"], "Words": p["word_count"],
                        "Status": p["status"], "Uploaded": p["created_at"]} for p in projs])
    q = st.text_input("Search by student or title")
    if q:
        df = df[df["Student"].str.contains(q, case=False) | df["Title"].str.contains(q, case=False)]
    st.dataframe(df, hide_index=True, width="stretch")
    sel = st.selectbox("Manage project", projs, format_func=plabel)
    c1, c2 = st.columns(2)
    c1.button("Open AI review", on_click=goto, args=("AI Paper Review", sel["id"]))
    with c2.popover("Delete project"):
        st.warning("Permanently deletes the paper text, AI review and supervisor decisions.")
        if st.checkbox("I understand", key=f"del_{sel['id']}") and st.button("Delete permanently"):
            db.delete_project(uid, sel["id"])
            st.rerun()


def page_history(uid):
    st.title("Review History")
    h = db.list_history(uid)
    if not h:
        st.info("No activity yet.")
        return
    df = pd.DataFrame(h)[["created_at", "action", "student", "title", "detail"]]
    f = st.multiselect("Filter by action", sorted(df["action"].unique()))
    st.dataframe(df[df["action"].isin(f)] if f else df, hide_index=True, width="stretch")


def page_reports(uid):
    st.title("Generate Reports")
    projs = [p for p in db.list_projects(uid) if db.get_review(uid, p["id"])]
    if not projs:
        st.info("Run an AI analysis on a paper first.")
    else:
        p = st.selectbox("Paper", projs, format_func=plabel)
        rv = db.get_review(uid, p["id"])
        approved = rv["status"] == "Approved"
        st.write("Status: " + ("**Approved** — report will be marked FINAL." if approved else "**Not approved** — report will be marked DRAFT."))
        if st.button("Generate PDF", type="primary"):
            pdf = report.build_report(p, rv["ai"], rv["supervisor"], st.session_state["user"]["full_name"], approved)
            db.log_report(uid, p["id"], f"review_{p['id']}.pdf", rv["status"], hashlib.sha256(pdf).hexdigest())
            st.session_state["rep"] = (p["id"], pdf)
        if st.session_state.get("rep", (None,))[0] == p["id"]:
            st.download_button("⬇ Download PDF", st.session_state["rep"][1], file_name=f"review_{p['id']}.pdf", mime="application/pdf")
    st.subheader("Generated reports")
    r = db.list_reports(uid)
    if r:
        st.dataframe(pd.DataFrame(r), hide_index=True, width="stretch")


def page_settings(uid):
    st.title("Settings")
    st.subheader("Groq API")
    st.write("API key: " + ("✅ configured (hidden)" if api_key() else "❌ not configured — add `GROQ_API_KEY` to Streamlit Secrets"))
    cur = model()
    st.session_state["model"] = st.selectbox("Model", config.MODELS, index=config.MODELS.index(cur) if cur in config.MODELS else 0)
    if st.button("Test connection"):
        try:
            st.success("Connected. Reply: " + ai_engine.test_connection(api_key(), model()))
        except Exception as e:
            st.error(f"Connection failed: {e}")
    st.subheader("Assessment criteria")
    for n, d in config.CRITERIA.items():
        st.markdown(f"- **{n}:** {d}")
    st.caption("AI ratings are indicative only. The supervisor's adjusted ratings and final decision are the authoritative judgment.")
    st.subheader("Privacy")
    st.caption("Papers are sent to the Groq API solely to generate feedback; this app never uses them for training. "
               "Review Groq's data-handling terms for your institution's compliance needs.")
    st.subheader("Change password")
    with st.form("pw"):
        o = st.text_input("Current password", type="password")
        n = st.text_input("New password", type="password")
        if st.form_submit_button("Update password"):
            err = utils.validate_password(n)
            if err:
                st.error(err)
            else:
                try:
                    db.change_password(uid, o, n)
                    st.success("Password updated.")
                except ValueError as e:
                    st.error(str(e))


# ============================================================ router
def main():
    user = st.session_state.get("user")
    if not user:
        auth_view()
        return
    with st.sidebar:
        st.markdown(f"### 🎓 {config.APP_NAME}")
        st.caption(f"Signed in as **{user['full_name']}**")
        st.radio("Navigation", PAGES, key="nav", label_visibility="collapsed")
        if st.button("Sign out"):
            st.session_state.clear()
            st.rerun()
    fn = {"Dashboard": page_dashboard, "Upload Research Paper": page_upload, "AI Paper Review": page_review,
          "Research Projects": page_projects, "Review History": page_history,
          "Generate Reports": page_reports, "Settings": page_settings}[st.session_state.get("nav", "Dashboard")]
    fn(user["id"])


main()
