"""Local web server for the PDF editor. Run: python app.py"""
import threading
import uuid
from collections import OrderedDict

import pymupdf
from flask import Flask, Response, jsonify, request, send_from_directory

import engine

MAX_UPLOAD_MB = 25
MAX_DOCS = 20
MAX_UNDO = 15
MAX_PIXELS = 12_000_000

app = Flask(__name__, static_folder="static")
app.config["MAX_CONTENT_LENGTH"] = MAX_UPLOAD_MB * 1024 * 1024

# Documents live in memory. Each entry holds a history of PDF versions.
DOCS = OrderedDict()
LOCK = threading.Lock()  # MuPDF is not thread safe


def entry(doc_id):
    if doc_id not in DOCS:
        raise engine.EditError("Session expired. Upload the file again.")
    DOCS.move_to_end(doc_id)
    return DOCS[doc_id]


def open_current(doc_id):
    return pymupdf.open(stream=entry(doc_id)["versions"][-1][0], filetype="pdf")


def check_page(doc, number):
    if not 0 <= number < doc.page_count:
        raise engine.EditError("No such page.")
    return doc[number]


@app.errorhandler(engine.EditError)
def on_edit_error(exc):
    return jsonify(error=str(exc)), 400


@app.errorhandler(413)
def on_too_large(_exc):
    return jsonify(error=f"File is larger than {MAX_UPLOAD_MB} MB."), 413


@app.errorhandler(Exception)
def on_error(exc):
    if hasattr(exc, "code") and isinstance(exc.code, int):
        return jsonify(error=str(exc)), exc.code
    app.logger.exception("edit failed")
    return jsonify(error="That edit failed. Your document was not changed."), 500


@app.get("/")
def index():
    return send_from_directory(app.static_folder, "index.html")


@app.post("/api/upload")
def upload():
    file = request.files.get("file")
    if not file:
        raise engine.EditError("Choose a PDF file.")
    with LOCK:
        doc = engine.open_upload(file.read())
        doc_id = uuid.uuid4().hex
        DOCS[doc_id] = {"versions": [(engine.export(doc), 0)], "name": file.filename or "document.pdf"}
        while len(DOCS) > MAX_DOCS:
            DOCS.popitem(last=False)
        sizes = [{"width": p.rect.width, "height": p.rect.height} for p in doc]
        return jsonify(id=doc_id, pages=sizes)


@app.get("/api/doc/<doc_id>/page/<int:number>")
def page_info(doc_id, number):
    with LOCK:
        doc = open_current(doc_id)
        return jsonify(engine.describe_page(check_page(doc, number)))


@app.get("/api/doc/<doc_id>/page/<int:number>.png")
def page_image(doc_id, number):
    with LOCK:
        page = check_page(open_current(doc_id), number)
        zoom = min(2.0, (MAX_PIXELS / max(abs(page.rect), 1)) ** 0.5)
        if request.args.get("thumb"):
            zoom = min(zoom, 220 / max(page.rect.width, 1))
        png = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom)).tobytes("png")
    return Response(png, mimetype="image/png", headers={"Cache-Control": "no-store"})


@app.post("/api/doc/<doc_id>/page/<int:number>/<kind>")
def edit(doc_id, number, kind):
    form = request.form
    with LOCK:
        doc = open_current(doc_id)
        page = check_page(doc, number)
        note = ""
        try:
            action = form.get("action", "")
            bbox = [float(v) for v in form["bbox"].split(",")] if form.get("bbox") else None
            if kind == "text":
                note = engine.edit_text(
                    doc, page, int(form["index"]), form["text"],
                    size=float(form["size"]) if form.get("size") else None,
                    color=form.get("color"), fit=form.get("fit") == "1",
                    offset=(float(form.get("dx", 0)), float(form.get("dy", 0))),
                )
            elif kind == "addtext":
                engine.add_text(
                    page, float(form["x"]), float(form["y"]), form["text"],
                    float(form.get("size", 12)), form.get("color", "#000000"),
                )
            elif kind == "image":
                upload_file = request.files.get("file")
                engine.edit_image(
                    doc, page, int(form["index"]), action, bbox,
                    upload_file.read() if upload_file else None,
                )
            elif kind == "figure":
                engine.edit_figure(doc, page, int(form["index"]), action, bbox)
            else:
                raise engine.EditError("Unknown edit.")
        except (KeyError, ValueError) as exc:
            raise engine.EditError("Invalid request.") from exc
        versions = entry(doc_id)["versions"]
        if note != "nothing to change":
            versions.append((engine.export(doc), number))
            del versions[: -(MAX_UNDO + 1)]
        remaining = len(versions) - 1
    return jsonify(note=note, undo=remaining)


@app.post("/api/doc/<doc_id>/undo")
def undo(doc_id):
    with LOCK:
        versions = entry(doc_id)["versions"]
        number = versions.pop()[1] if len(versions) > 1 else None
        return jsonify(page=number, undo=len(versions) - 1)


@app.get("/api/doc/<doc_id>/download")
def download(doc_id):
    with LOCK:
        doc = open_current(doc_id)
        try:
            doc.subset_fonts()  # keeps the file small
            data = engine.export(doc)
        except Exception:
            data = entry(doc_id)["versions"][-1][0]
        name = entry(doc_id)["name"].rsplit(".", 1)[0]
    safe = "".join(c for c in name if c.isascii() and (c.isalnum() or c in " _-")) or "document"
    return Response(
        data, mimetype="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{safe} edited.pdf"'},
    )


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=False)
