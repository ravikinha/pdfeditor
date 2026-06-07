"""
app.py — Flask server for the PDF text editor.

Routes
------
GET  /                       -> editor UI
POST /api/open               -> upload a PDF, returns doc_id + page count
GET  /api/page/<doc_id>/<n>  -> rendered page image + editable spans
POST /api/save/<doc_id>      -> apply edits, returns the edited PDF
GET  /api/download/<doc_id>  -> download the current (edited) PDF

This is a single-user local tool: open documents live in an in-memory dict.
"""

from __future__ import annotations

import io
import uuid

from flask import (
    Flask, request, jsonify, send_file, render_template, abort,
)

from pdf_engine import PdfDocument

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 200 * 1024 * 1024  # 200 MB

# doc_id -> {"pdf": PdfDocument, "name": str}
DOCS: dict[str, dict] = {}


@app.route("/")
def index():
    return render_template("index.html")


@app.post("/api/open")
def open_pdf():
    if "file" not in request.files:
        return jsonify(error="no file uploaded"), 400
    f = request.files["file"]
    if not f.filename.lower().endswith(".pdf"):
        return jsonify(error="please upload a .pdf file"), 400
    data = f.read()
    try:
        pdf = PdfDocument(data)
    except Exception as ex:
        return jsonify(error=f"could not open PDF: {ex}"), 400

    doc_id = uuid.uuid4().hex[:12]
    DOCS[doc_id] = {"pdf": pdf, "name": f.filename}
    return jsonify(doc_id=doc_id, name=f.filename, pages=pdf.page_count)


@app.get("/api/page/<doc_id>/<int:n>")
def get_page(doc_id: str, n: int):
    entry = DOCS.get(doc_id)
    if not entry:
        abort(404)
    pdf: PdfDocument = entry["pdf"]
    if n < 0 or n >= pdf.page_count:
        abort(404)
    dpi = int(request.args.get("dpi", 150))
    dpi = max(72, min(dpi, 300))
    return jsonify(pdf.render_page(n, dpi=dpi))


@app.post("/api/save/<doc_id>")
def save_edits(doc_id: str):
    entry = DOCS.get(doc_id)
    if not entry:
        abort(404)
    pdf: PdfDocument = entry["pdf"]
    payload = request.get_json(force=True)
    edits = payload.get("edits", [])
    if edits:
        try:
            pdf.apply_edits(edits)
        except Exception as ex:
            return jsonify(error=f"failed to apply edits: {ex}"), 500
    return jsonify(ok=True, applied=len(edits))


@app.get("/api/download/<doc_id>")
def download(doc_id: str):
    entry = DOCS.get(doc_id)
    if not entry:
        abort(404)
    pdf: PdfDocument = entry["pdf"]
    data = pdf.to_bytes()
    name = entry["name"]
    out_name = name[:-4] + "-edited.pdf" if name.lower().endswith(".pdf") else name + "-edited.pdf"
    return send_file(
        io.BytesIO(data),
        mimetype="application/pdf",
        as_attachment=True,
        download_name=out_name,
    )


@app.post("/api/close/<doc_id>")
def close_doc(doc_id: str):
    entry = DOCS.pop(doc_id, None)
    if entry:
        entry["pdf"].close()
    return jsonify(ok=True)


if __name__ == "__main__":
    import os
    port = int(os.environ.get("PORT", 5050))
    print(f"\n  PDF Editor running at  http://127.0.0.1:{port}\n")
    app.run(host="127.0.0.1", port=port, debug=False, threaded=True)
