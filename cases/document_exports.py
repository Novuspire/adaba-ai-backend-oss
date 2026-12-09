"""Deterministic, in-memory exports. No remote content, macros or document uploads."""
from io import BytesIO
import hashlib
import os
import re
from pathlib import Path
import unicodedata
from xml.sax.saxutils import escape
from docx import Document
from docx.shared import Inches, Pt
from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.pagesizes import A4
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer

DOCUMENT_TYPES = {"affidavit": "Draft affidavit", "evidence_inventory": "Evidence inventory",
    "clarifications": "Lawyer clarification questions", "case_summary": "Case assessment"}
NOTICE = "INTERNAL DRAFT — for human review. Not sworn, signed or filed."

def readable_document_text(kind, text):
    if kind != "affidavit" or not text:
        return text
    labels = {"deponent_full_name": "Full name of the person making this statement",
        "basis_of_knowledge_for_each_paragraph": "How you know the facts in each paragraph"}
    return re.sub(r"(?m)^([a-z][a-z0-9_]+): (\[TO BE CONFIRMED\])$",
        lambda match: labels.get(match[1], match[1].replace("_", " ").capitalize()) + ": " + match[2], text)


def document_body(result, kind, reviewed_violations=None):
    pack = result.get("case_preparation")
    if not pack:
        raise ValueError("No preparation pack exists for this assessment. Request reprocessing.")
    if kind == "affidavit":
        text = pack["affidavit"].get("rendered_text")
        if not text:
            raise ValueError("This affidavit is not ready to download. Review the missing requirements.")
        return readable_document_text(kind, text)
    if kind == "evidence_inventory":
        inventory = pack["evidence_inventory"]
        return "\n\n".join([inventory["notice"], *(f"{index}. {item['kind']} — {item['id']}\n"
            f"Description: {item.get('description') or 'Not supplied'}\nContents/authenticity: not examined."
            for index, item in enumerate(inventory["items"], 1))]) if inventory["items"] else inventory["notice"] + "\n\nNo evidence submitted."
    if kind == "clarifications":
        questions = pack["lawyer_clarification_questions"]
        return "\n\n".join(f"{index}. {text}" for index, text in enumerate(questions, 1)) or "No clarification questions were generated."
    lines = ["Summary", *[item["text"] for item in result["summary"]], "Timeline"]
    lines += [f"{item.get('reported_time') or 'Time not specified'}: {item['text']}" for item in result["timeline"]]
    if reviewed_violations is None:
        lines += ["Suggested violations — tentative, for legal review"]
        for item in result["possible_violations"]:
            lines += [item["category"], item["reasoning"], *item["uncertainties"]]
    else:
        lines += ["Lawyer-reviewed classifications — supersede the AI suggestions; not a court finding"]
        if not reviewed_violations: lines += ["No violations identified in this review."]
        for item in reviewed_violations:
            lines += [item["category"], item["reasoning"], *item["uncertainties"]]
            lines += ["Selected source: " + source_id for source_id in item["source_ids"]]
    lines += ["Limitations", *result["limitations"], "Retrieved legal sources"]
    for source in result.get("retrieved_sources", []):
        lines += [source["source_id"], "Version: " + source["source_version"], source["text"]]
    lines += ["Report references"]
    seen = set()
    references = [ref for fact in [*result["summary"], *result["timeline"]] for ref in fact["references"]]
    references += [ref for item in result["possible_violations"] for ref in item["report_references"]]
    for ref in references:
        key = (ref["item_id"], ref["quote"])
        if key not in seen:
            lines += [ref["item_id"] + ": " + ref["quote"]]; seen.add(key)
    return "\n\n".join(lines)


def clean_text(text):
    return "".join(char for char in text if char in "\n\t" or unicodedata.category(char) not in {"Cc", "Cs"})


def render_document(title, body, metadata, output_format):
    title, body = clean_text(title), clean_text(body)
    buffer = BytesIO()
    if output_format == "docx":
        doc = Document()
        section = doc.sections[0]
        section.top_margin = section.bottom_margin = Inches(.8)
        style = doc.styles["Normal"]
        style.font.name = "Arial"; style.font.size = Pt(11)
        style.paragraph_format.space_after = Pt(8)
        doc.add_paragraph(NOTICE)
        doc.add_heading(title, level=0)
        for line in metadata: doc.add_paragraph(clean_text(line), style="Caption")
        for paragraph in body.split("\n"):
            if paragraph.strip(): doc.add_paragraph(paragraph)
        section.footer.paragraphs[0].text = NOTICE
        doc.save(buffer)
    else:
        path = Path(os.environ.get("CASE_DOCUMENT_FONT_PATH", str(Path(__file__).resolve().parents[1] / "assets/fonts/NotoSans-Regular.ttf")))
        font_name = "CaseDocument-" + hashlib.sha256(str(path).encode()).hexdigest()[:12]
        if font_name not in pdfmetrics.getRegisteredFontNames(): pdfmetrics.registerFont(TTFont(font_name, str(path)))
        text = "\n".join([title, body, NOTICE, *metadata])
        font = pdfmetrics.getFont(font_name)
        if any(not char.isspace() and ord(char) not in font.face.charToGlyph for char in text):
            raise ValueError("The configured PDF font does not cover this document's characters. Download Word or configure a suitable font.")
        # Shaping for complex scripts needs an explicitly tested renderer. Never
        # silently substitute disconnected/reordered glyphs in a legal draft.
        if any(unicodedata.bidirectional(char) in {"R", "AL"} for char in text):
            raise ValueError("This PDF renderer does not support this writing direction. Download Word instead.")
        normal = ParagraphStyle("Body", fontName=font_name, fontSize=10.5, leading=16, spaceAfter=8,
            alignment=TA_LEFT, splitLongWords=True)
        heading = ParagraphStyle("Title", parent=normal, fontSize=19, leading=25, spaceAfter=14)
        small = ParagraphStyle("Meta", parent=normal, fontSize=8, leading=12, textColor=colors.HexColor("#475569"))
        flow = [Paragraph(escape(NOTICE), small), Paragraph(escape(title), heading)]
        flow += [Paragraph(escape(clean_text(line)), small) for line in metadata]
        flow += [Spacer(1, 12)]
        flow += [Paragraph(escape(paragraph).replace("\t", "    "), normal) for paragraph in body.split("\n") if paragraph.strip()]
        def footer(canvas, document):
            canvas.saveState(); canvas.setFont(font_name, 8)
            canvas.drawString(45, 25, "Internal draft • Page " + str(document.page)); canvas.restoreState()
        SimpleDocTemplate(buffer, pagesize=A4, rightMargin=48, leftMargin=48, topMargin=42, bottomMargin=45).build(flow, onFirstPage=footer, onLaterPages=footer)
    return buffer.getvalue()
