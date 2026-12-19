"""PDF review report (ReportLab). Only supervisor-accepted AI items are included."""
from __future__ import annotations

import io
from datetime import datetime
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import cm
from reportlab.platypus import KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

import config
import utils

NAVY = colors.HexColor("#1f4e79")
_MAP = {"\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"', "\u2013": "-", "\u2014": "-", "\u2026": "...", "\u2022": "-"}


def _t(s):
    """Escape for ReportLab and make Helvetica-safe (Latin-1)."""
    s = str(s or "")
    for k, v in _MAP.items():
        s = s.replace(k, v)
    return escape(s.encode("latin-1", "replace").decode("latin-1")).replace("\n", "<br/>")


def build_report(project: dict, ai: dict, sup: dict, supervisor_name: str, approved: bool) -> bytes:
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=2 * cm, rightMargin=2 * cm, topMargin=2 * cm, bottomMargin=2 * cm,
                            title=f"Review - {project['title']}"[:100], author=supervisor_name)
    ss = getSampleStyleSheet()
    H1 = ParagraphStyle("H1", parent=ss["Title"], textColor=NAVY, fontSize=20, alignment=TA_CENTER)
    H2 = ParagraphStyle("H2", parent=ss["Heading2"], textColor=NAVY, spaceBefore=12, spaceAfter=4)
    H3 = ParagraphStyle("H3", parent=ss["Heading3"], textColor=colors.HexColor("#333333"), spaceBefore=6, spaceAfter=2)
    B = ParagraphStyle("B", parent=ss["BodyText"], fontSize=9.5, leading=13)
    BL = ParagraphStyle("BL", parent=B, leftIndent=12, bulletIndent=2)
    NOTE = ParagraphStyle("N", parent=B, fontSize=8.5, textColor=colors.HexColor("#555555"))

    def bullets(items):
        return [Paragraph(_t(i), BL, bulletText="\u2022") for i in items]

    story = [Paragraph("Research Paper Review Report", H1), Spacer(1, 6)]
    status = "FINAL (approved by supervisor)" if approved else "DRAFT (not yet approved)"
    rows = [
        ["Student", project["student_name"]], ["Department", project.get("department", "")],
        ["Academic level", project.get("academic_level", "")], ["Research field", project.get("research_field", "")],
        ["Paper title", project["title"]], ["File", project.get("file_name", "")],
        ["Supervisor", supervisor_name], ["Review status", status],
        ["Supervisor's decision", sup.get("final_decision", "Not decided")],
        ["Generated", datetime.now().strftime("%Y-%m-%d %H:%M")],
    ]
    tbl = Table([[Paragraph(f"<b>{_t(a)}</b>", B), Paragraph(_t(b), B)] for a, b in rows], colWidths=[4.2 * cm, 12.8 * cm])
    tbl.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.4, colors.lightgrey),
                             ("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#eef3f8")), ("VALIGN", (0, 0), (-1, -1), "TOP")]))
    story += [tbl, Spacer(1, 6),
              Paragraph("Content marked 'AI-assisted' was produced by an AI model and then accepted or edited by the supervisor. "
                        "AI ratings are indicative and are not academic grades.", NOTE)]

    # Overall assessment
    story.append(Paragraph("1. Overall Assessment", H2))
    a = ai.get("assessment", {})
    if sup.get("overall_comment"):
        story += [Paragraph("Supervisor's overall comments", H3), Paragraph(_t(sup["overall_comment"]), B)]
    if a.get("overall_summary"):
        story += [Paragraph("AI-generated summary (AI-assisted)", H3), Paragraph(_t(a["overall_summary"]), B)]
    if a.get("priority_actions"):
        story += [Paragraph("AI-suggested priority actions", H3)] + bullets(a["priority_actions"])
    crit_rows = [[Paragraph("<b>Criterion</b>", B), Paragraph("<b>AI (indicative)</b>", B), Paragraph("<b>Supervisor</b>", B)]]
    for name in config.CRITERIA:
        ai_r = a.get("criteria", {}).get(name, {}).get("rating", "-")
        crit_rows.append([Paragraph(_t(name), B), f"{ai_r} / 5", f"{sup.get('criteria', {}).get(name, ai_r)} / 5"])
    ct = Table(crit_rows, colWidths=[9 * cm, 3.7 * cm, 3.7 * cm])
    ct.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.4, colors.lightgrey), ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#eef3f8"))]))
    story += [Spacer(1, 4), ct, Paragraph("Scale: 1 = weak, 5 = strong. Criteria are defined in the application's Settings page.", NOTE)]

    # Strengths / weaknesses summary
    S, W, R = [], [], []
    for key, title in config.SECTIONS:
        fb = ai.get("sections", {}).get(key, {})
        S += [f"{title}: {x}" for x in utils.accepted_items(fb, sup, key, "strengths")]
        W += [f"{title}: {x}" for x in utils.accepted_items(fb, sup, key, "weaknesses") + utils.accepted_items(fb, sup, key, "missing")]
        R += [f"{title}: {x}" for x in utils.accepted_items(fb, sup, key, "suggestions")]
    story.append(Paragraph("2. Strengths and Weaknesses (accepted items)", H2))
    story += [Paragraph("Strengths", H3)] + (bullets(S) or [Paragraph("None recorded.", B)])
    story += [Paragraph("Weaknesses and missing information", H3)] + (bullets(W) or [Paragraph("None recorded.", B)])
    story += [Paragraph("3. Improvement Recommendations (accepted items)", H2)] + (bullets(R) or [Paragraph("None recorded.", B)])

    # Section-wise
    story.append(Paragraph("4. Section-wise Feedback", H2))
    for key, title in config.SECTIONS:
        fb = ai.get("sections", {}).get(key, {})
        block = [Paragraph(title, H3)]
        if not fb.get("found"):
            block.append(Paragraph("Section not detected in the document.", NOTE))
        has = False
        for f, label in config.FIELDS.items():
            items = utils.accepted_items(fb, sup, key, f)
            if items:
                has = True
                block.append(Paragraph(f"<b>{_t(label)}</b>", B))
                block += bullets(items)
        com = sup.get("section_comments", {}).get(key, "").strip()
        if com:
            has = True
            block += [Paragraph("<b>Supervisor comment</b>", B), Paragraph(_t(com), B)]
        if fb.get("found") and not has:
            block.append(Paragraph("No feedback items accepted for this section.", NOTE))
        story.append(KeepTogether(block[:3]))
        story += block[3:]

    # Language + citations
    g = [(i, x) for i, x in enumerate(ai.get("grammar", [])) if sup.get("items", {}).get(f"grammar|{i}", {}).get("decision") == "Accept"]
    story.append(Paragraph("5. Language Corrections (accepted)", H2))
    if g:
        for i, x in g:
            sug = sup["items"][f"grammar|{i}"].get("text") or x["suggestion"]
            story.append(Paragraph(f"<b>Original:</b> {_t(x['original'])}<br/><b>Suggested:</b> {_t(sug)}", BL, bulletText="\u2022"))
    else:
        story.append(Paragraph("None recorded.", B))
    c = ai.get("citations", {})
    story.append(Paragraph("6. Citation and Reference Consistency", H2))
    story.append(Paragraph(f"Style detected: {_t(c.get('style'))}. In-text citations: {c.get('in_text_count', 0)}. "
                           f"Reference entries: {c.get('reference_count', 0)}.", B))
    for label, k in [("Cited in text but missing from reference list", "cited_not_in_list"),
                     ("Reference entries never cited in the text", "uncited_references"),
                     ("Possibly incomplete references", "incomplete_references")]:
        if c.get(k):
            story += [Paragraph(label, H3)] + bullets(c[k][:25])
    story.append(Paragraph("Automated rule-based check of internal consistency only. No source was verified against an external database.", NOTE))

    story.append(Paragraph("7. Supervisor's Final Judgment", H2))
    story.append(Paragraph(f"Decision: <b>{_t(sup.get('final_decision', 'Not decided'))}</b> &nbsp;|&nbsp; Status: <b>{_t(status)}</b>", B))
    story.append(Paragraph(_t(sup.get("overall_comment") or "No overall comment."), B))

    meta = ai.get("meta", {})

    def footer(canvas, d):
        canvas.saveState()
        canvas.setFont("Helvetica", 7.5)
        canvas.setFillColor(colors.grey)
        canvas.drawString(2 * cm, 1.1 * cm, f"AI-assisted review (model: {meta.get('model','n/a')}). Confidential student work.")
        canvas.drawRightString(A4[0] - 2 * cm, 1.1 * cm, f"Page {d.page}")
        canvas.restoreState()

    doc.build(story, onFirstPage=footer, onLaterPages=footer)
    return buf.getvalue()
