"""PDF editing operations built on PyMuPDF.

Every function takes an open pymupdf.Document and changes it in place.
Coordinates are PDF points measured from the top-left of the page.
"""
import io
import math
import re
import uuid

import pymupdf

pymupdf.TOOLS.set_small_glyph_heights(True)


class EditError(Exception):
    """A problem that should be shown to the user."""


# ---------------------------------------------------------------- reading

def open_upload(data: bytes) -> pymupdf.Document:
    try:
        doc = pymupdf.open(stream=data, filetype="pdf")
    except Exception as exc:
        raise EditError("This file could not be read as a PDF.") from exc
    if doc.needs_pass:
        raise EditError("This PDF is password protected. Remove the password first.")
    if doc.page_count == 0:
        raise EditError("This PDF has no pages.")
    # Turning rotated pages into unrotated ones (same appearance) keeps all
    # later coordinate maths simple.
    for page in doc:
        if page.rotation:
            page.remove_rotation()
    return doc


def _cell_edges(page):
    """Vertical rules (table borders), used to keep table cells separate."""
    edges = []
    for path in page.get_drawings():
        for item in path["items"]:
            if item[0] == "l" and abs(item[1].x - item[2].x) < 0.5:
                edges.append((item[1].x, *sorted((item[1].y, item[2].y))))
            elif item[0] == "re":
                r = item[1]
                edges += [(r.x0, r.y0, r.y1), (r.x1, r.y0, r.y1)]
    return edges


def _pieces(span, edges, horizontal):
    """Split a span at wide gaps (columns) and at table borders."""
    pieces, current, last = [], [], None
    for char in span["chars"]:
        if char["c"].isspace():
            current.append(char)
            continue
        if last and horizontal:
            left, right = last["bbox"][2], char["bbox"][0]
            middle = (char["bbox"][1] + char["bbox"][3]) / 2
            ruled = any(
                left - 0.3 <= x <= right + 0.3 and y0 <= middle <= y1
                for x, y0, y1 in edges
            )
            if right - left > span["size"] or (ruled and right - left > 0.5):
                pieces.append(current)
                current = []
        current.append(char)
        last = char
    pieces.append(current)
    for chars in pieces:
        while chars and chars[0]["c"].isspace():
            chars = chars[1:]
        while chars and chars[-1]["c"].isspace():
            chars = chars[:-1]
        if chars:
            box = pymupdf.Rect(chars[0]["bbox"])
            for char in chars[1:]:
                box |= pymupdf.Rect(char["bbox"])
            placed = [(c["c"], pymupdf.Point(c["origin"])) for c in chars]
            yield "".join(c["c"] for c in chars), box, placed


def text_runs(page):
    """Runs of same-styled text. Each one is a clickable, editable item."""
    runs = []
    edges = _cell_edges(page)
    flags = pymupdf.TEXTFLAGS_RAWDICT & ~pymupdf.TEXT_PRESERVE_IMAGES
    for block in page.get_text("rawdict", flags=flags)["blocks"]:
        for line in block.get("lines", []):
            horizontal = line["dir"][0] > 0.99
            previous = None
            for span in line["spans"]:
                style = (span["font"], round(span["size"], 1), span["color"])
                for text, box, placed in _pieces(span, edges, horizontal):
                    if (
                        previous
                        and previous["style"] == style
                        and horizontal
                        and 0 <= box.x0 - previous["bbox"].x1 < 0.1
                    ):
                        previous["text"] += text
                        previous["bbox"] |= box
                        previous["chars"] += placed
                        continue
                    previous = {
                        "style": style,
                        "text": text,
                        "bbox": box,
                        "origin": placed[0][1],
                        "chars": placed,
                        "dir": line["dir"],
                        "font": span["font"],
                        "size": span["size"],
                        "color": span["color"],
                        "flags": span["flags"],
                    }
                    runs.append(previous)
    return runs


def figure_boxes(page):
    """Groups of vector shapes (charts, diagrams, lines, boxes)."""
    if not page.get_drawings():
        return []
    page_area = abs(page.rect)
    boxes = []
    for rect in page.cluster_drawings():
        rect = rect & page.rect
        if rect.width < 8 or rect.height < 8 or abs(rect) > 0.9 * page_area:
            continue
        boxes.append(rect)
    return boxes


def image_boxes(page):
    page._image_info = None  # PyMuPDF caches this, even after edits
    return page.get_image_info(xrefs=True)


def describe_page(page):
    images = image_boxes(page)
    runs = text_runs(page)
    scanned = not runs and any(
        abs(pymupdf.Rect(i["bbox"]) & page.rect) > 0.8 * abs(page.rect) for i in images
    )
    return {
        "width": page.rect.width,
        "height": page.rect.height,
        "scanned": scanned,
        "texts": [
            {
                "bbox": list(r["bbox"]),
                "text": r["text"],
                "font": r["font"],
                "size": round(r["size"], 2),
                "color": "#%06x" % r["color"],
            }
            for r in runs
        ],
        "images": [{"bbox": list(i["bbox"])} for i in images],
        "figures": [{"bbox": list(b)} for b in figure_boxes(page)],
    }


def _item(items, index):
    if not 0 <= index < len(items):
        raise EditError("That item no longer exists. Reload the page and try again.")
    return items[index]


# ---------------------------------------------------------------- fonts

def _norm(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.split("+")[-1].lower())


def _chars_used(doc, font_name):
    used, wanted = set(), _norm(font_name)
    for number in range(min(doc.page_count, 100)):
        for block in doc[number].get_text("dict")["blocks"]:
            for line in block.get("lines", []):
                for span in line["spans"]:
                    if _norm(span["font"]) == wanted:
                        used.update(span["text"])
    return used


def _covers(font, text):
    return all(ch.isspace() or font.has_glyph(ord(ch)) for ch in text)


def pick_font(doc, page, run, text):
    """Return (font, note). Prefer the PDF's own font, else a close match."""
    used = _chars_used(doc, run["font"])
    # Embedded fonts are often subsets, so only reuse one when every new
    # character already appears somewhere in that font.
    if all(ch.isspace() or ch in used for ch in text):
        for xref, _ext, _type, basefont, *_ in page.get_fonts(full=True):
            if _norm(basefont) != _norm(run["font"]):
                continue
            buffer = doc.extract_font(xref)[3]
            if not buffer:
                continue
            try:
                font = pymupdf.Font(fontbuffer=buffer)
            except Exception:
                continue
            if _covers(font, text):
                return font, "original font"

    name = run["font"].lower()
    bold = bool(run["flags"] & 16) or "bold" in name
    italic = bool(run["flags"] & 2) or "italic" in name or "oblique" in name
    sans = any(w in name for w in ("sans", "arial", "helvetica", "calibri", "verdana"))
    if "courier" in name or "mono" in name or run["flags"] & 8:
        codes = ("cour", "cobo", "coit", "cobi")
    elif not sans and ("times" in name or "serif" in name or run["flags"] & 4):
        codes = ("tiro", "tibo", "tiit", "tibi")
    else:
        codes = ("helv", "hebo", "heit", "hebi")
    style = int(bold) + 2 * int(italic)

    candidates = [codes[style], ("notos", "notosbo", "notosit", "notosbi")[style], "cjk"]
    for code in candidates:
        font = pymupdf.Font(code)
        if _covers(font, text):
            if _norm(font.name) == _norm(run["font"]):  # a standard PDF font
                return font, "original font"
            return font, f"substitute font ({font.name})"
    raise EditError(
        "No available font can draw some of these characters. "
        "Indian and Arabic scripts are not supported yet."
    )


def _glyph_font(doc, page, name):
    """xref of an Identity-H TrueType font that can be written by glyph id."""
    wanted = _norm(name)
    # One font may be listed under several resource names; count it once.
    matches = {f[0]: f for f in page.get_fonts(full=True) if _norm(f[3]) == wanted}
    if len(matches) != 1:  # two subsets of one font use different glyph ids
        return None
    xref, _ext, kind, _base, _name, encoding, *_ = next(iter(matches.values()))
    if kind != "Type0" or encoding != "Identity-H":
        return None
    found = re.search(r"(\d+) 0 R", doc.xref_get_key(xref, "DescendantFonts")[1])
    if not found:
        return None
    child = int(found.group(1))
    inner = doc.xref_get_key(child, "DescendantFonts")[1]  # indirect array
    if doc.xref_get_key(child, "Subtype")[1] == "null":
        nested = re.search(r"(\d+) 0 R", doc.xref_object(child) + inner)
        if not nested:
            return None
        child = int(nested.group(1))
    if doc.xref_get_key(child, "Subtype")[1] != "/CIDFontType2":
        return None
    if doc.xref_get_key(child, "CIDToGIDMap")[1] not in ("null", "/Identity"):
        return None
    return xref


def native_font(doc, page, run, text):
    """Reuse an embedded Identity-H TrueType font by writing its glyph ids.

    Most exporters (browsers, Word) embed fonts this way, without the lookup
    table pick_font needs. Returns None if this route cannot draw `text`.
    """
    xref = _glyph_font(doc, page, run["font"])
    if xref is None:
        return None
    wanted = _norm(run["font"])
    glyphs = {}  # character -> (glyph id, width per point of font size)
    for span in page.get_texttrace():
        if _norm(span["font"]) != wanted or span["size"] <= 0:
            continue
        horizontal = abs(span["dir"][0]) >= abs(span["dir"][1])
        for code, gid, _origin, box in span["chars"]:
            if code > 0 and gid > 0:
                length = box[2] - box[0] if horizontal else box[3] - box[1]
                glyphs[chr(code)] = (gid, length / span["size"])
    if not all(ch in glyphs for ch in text):
        return None
    return {
        "xref": xref,
        "codes": "".join("%04x" % glyphs[ch][0] for ch in text),
        "width": sum(glyphs[ch][1] for ch in text),
    }


def _write_glyphs(doc, page, xref, placed, direction, size, rgb):
    """Write (glyph ids in hex, position) pairs using an existing font."""
    name = "Ed" + uuid.uuid4().hex[:10]  # must never replace an earlier one
    target, path = page.xref, "Resources/Font"
    kind, value = doc.xref_get_key(page.xref, "Resources")
    if kind == "xref":
        target, path = int(value.split()[0]), "Font"
    kind, value = doc.xref_get_key(target, path)
    if kind == "xref":
        target, path = int(value.split()[0]), ""
    doc.xref_set_key(target, f"{path}/{name}".lstrip("/"), "%d 0 R" % xref)

    cos, sin = direction[0], -direction[1]
    ops = ["q BT /%s %.4f Tf %.4f %.4f %.4f rg" % (name, size, *rgb)]
    for codes, point in placed:
        origin = point * ~page.transformation_matrix
        ops.append("%.5f %.5f %.5f %.5f %.4f %.4f Tm <%s> Tj" % (
            cos, sin, -sin, cos, origin.x, origin.y, codes))
    ops.append("ET Q\n")
    contents = page.read_contents()
    stream = page.get_contents()[0]
    doc.update_stream(stream, b"q\n" + contents + b"\nQ\n" + "\n".join(ops).encode())
    page.set_contents(stream)


# ---------------------------------------------------------------- text

def _write(page, origin, text, font, size, color, direction=(1, 0)):
    if not page.is_wrapped:
        page.wrap_contents()
    writer = pymupdf.TextWriter(page.rect)
    writer.append(origin, text, font=font, fontsize=size)
    angle = math.degrees(math.atan2(direction[1], direction[0]))
    morph = None
    if abs(angle) > 0.1:
        morph = (pymupdf.Point(origin), pymupdf.Matrix(-angle))
    writer.write_text(page, color=color, morph=morph)


def _erase_run(page, run):
    """Remove the characters of one run without touching anything else."""
    box = pymupdf.Rect(run["bbox"])
    # A thin strip through the middle of the run, so that characters on the
    # lines above and below are not caught.
    dx, dy = run["dir"]
    if abs(dx) >= abs(dy):
        middle, half = (box.y0 + box.y1) / 2, box.height * 0.08
        strip = pymupdf.Rect(box.x0 + 0.5, middle - half, box.x1 - 0.5, middle + half)
    else:
        middle, half = (box.x0 + box.x1) / 2, box.width * 0.08
        strip = pymupdf.Rect(middle - half, box.y0 + 0.5, middle + half, box.y1 - 0.5)
    links = page.get_links()
    page.add_redact_annot(strip, fill=False)
    page.apply_redactions(
        images=pymupdf.PDF_REDACT_IMAGE_NONE,
        graphics=pymupdf.PDF_REDACT_LINE_ART_NONE,
        text=pymupdf.PDF_REDACT_TEXT_REMOVE,
    )
    remaining = [tuple(l["from"]) for l in page.get_links()]
    for link in links:  # redaction drops links it overlaps; put them back
        if tuple(link["from"]) not in remaining:
            page.insert_link(link)


def _move_run(doc, page, run, offset):
    """Move text without changing it, keeping each character's spacing."""
    wanted, (dx, dy), start = _norm(run["font"]), run["dir"], run["origin"]
    area = run["bbox"] + (-0.5, -0.5, 0.5, 0.5)
    rgb = _rgb("#%06x" % run["color"])

    xref = _glyph_font(doc, page, run["font"])
    glyphs = []
    if xref is not None:
        for span in page.get_texttrace():
            if _norm(span["font"]) != wanted or abs(span["size"] - run["size"]) > 0.1:
                continue
            for _code, gid, origin, _box in span["chars"]:
                point = pymupdf.Point(origin)
                off_line = abs((point.x - start.x) * dy - (point.y - start.y) * dx)
                if gid > 0 and off_line < 0.5 and area.contains(point):
                    glyphs.append(("%04x" % gid, point + offset))

    font, note = None, "moved"
    if not glyphs:
        font, label = pick_font(doc, page, run, run["text"])
        if label != "original font":
            note = f"moved, using a {label}"
    _erase_run(page, run)
    if glyphs:
        _write_glyphs(doc, page, xref, glyphs, run["dir"], run["size"], rgb)
    elif dx > 0.99:
        if not page.is_wrapped:
            page.wrap_contents()
        writer = pymupdf.TextWriter(page.rect)
        for char, point in run["chars"]:
            writer.append(point + offset, char, font=font, fontsize=run["size"])
        writer.write_text(page, color=rgb)
    else:
        _write(page, start + offset, run["text"], font, run["size"], rgb, run["dir"])
    return note


def edit_text(doc, page, index, new_text, size=None, color=None, fit=False,
              offset=(0, 0)):
    run = _item(text_runs(page), index)
    new_text = new_text.replace("\r", "").replace("\n", " ")
    size = float(size or run["size"])
    if not 1 <= size <= 400:
        raise EditError("Font size must be between 1 and 400.")
    color = color or "#%06x" % run["color"]
    rgb = _rgb(color)
    offset = pymupdf.Point(offset)
    if not all(math.isfinite(v) for v in offset):
        raise EditError("Invalid position.")

    if not new_text.strip():
        _erase_run(page, run)
        return "deleted"
    unchanged = (
        new_text == run["text"]
        and abs(size - run["size"]) < 0.01
        and color.lower() == "#%06x" % run["color"]
    )
    if unchanged:
        if abs(offset) < 0.01:
            return "nothing to change"
        return _move_run(doc, page, run, offset)

    # Work out the font before erasing, while its glyphs are still on the page.
    native = native_font(doc, page, run, new_text)
    font, note = (None, "original font") if native else pick_font(doc, page, run, new_text)
    _erase_run(page, run)
    if fit:
        dx, dy = run["dir"]
        room = run["bbox"].width if abs(dx) >= abs(dy) else run["bbox"].height
        length = native["width"] * size if native else font.text_length(new_text, size)
        if length > room * 1.005:
            size *= room / length
    origin = run["origin"] + offset
    if native:
        _write_glyphs(doc, page, native["xref"], [(native["codes"], origin)],
                      run["dir"], size, rgb)
    else:
        _write(page, origin, new_text, font, size, rgb, run["dir"])
    return note


def add_text(page, x, y, text, size=12, color="#000000"):
    if not text.strip():
        raise EditError("Type some text first.")
    for code in ("helv", "notos", "cjk"):
        font = pymupdf.Font(code)
        if _covers(font, text):
            _write(page, pymupdf.Point(x, y + size), text, font, size, _rgb(color))
            return
    raise EditError("No available font can draw some of these characters.")


def _rgb(value: str):
    if not re.fullmatch(r"#[0-9a-fA-F]{6}", value or ""):
        raise EditError("Invalid colour.")
    return tuple(int(value[i : i + 2], 16) / 255 for i in (1, 3, 5))


def _rect(values):
    rect = pymupdf.Rect(values)
    if not all(math.isfinite(v) for v in rect) or rect.width < 2 or rect.height < 2:
        raise EditError("That size is too small.")
    return rect


# ---------------------------------------------------------------- images

def edit_image(doc, page, index, action, bbox=None, data=None):
    page.clean_contents()  # one tidy content stream
    images = image_boxes(page)
    info = _item(images, index)
    xref = info["xref"]
    names = [i[7] for i in page.get_images(full=True) if i[0] == xref and i[9] == 0]
    stream = page.read_contents()
    hits = []
    for name in set(names):
        pattern = rb"/" + re.escape(name.encode()) + rb"\s+Do(?![A-Za-z])"
        hits += [(m.start(), m.end(), name) for m in re.finditer(pattern, stream)]
    hits.sort()
    same = [i for i, other in enumerate(images) if other["xref"] == xref]
    if not xref or len(hits) != len(same):
        raise EditError(
            "This image is stored in a way this version cannot edit "
            "(inline, or inside a grouped object)."
        )
    start, end, name = hits[same.index(index)]

    new_stream = stream[:start] + stream[end:]
    if action == "move":
        old, new = pymupdf.Rect(info["bbox"]), _rect(bbox)
        to_new = (
            pymupdf.Matrix(1, 0, 0, 1, -old.x0, -old.y0)
            * pymupdf.Matrix(new.width / old.width, new.height / old.height)
            * pymupdf.Matrix(1, 0, 0, 1, new.x0, new.y0)
        )
        # Image matrix in PDF space, then the same matrix after the move.
        flip = pymupdf.Matrix(1, 0, 0, -1, 0, 1)
        to_page = page.transformation_matrix
        placed = ~flip * pymupdf.Matrix(info["transform"]) * ~to_page
        moved = placed * to_page * to_new * ~to_page
        numbers = " ".join(f"{v:.5f}" for v in moved)
        new_stream = (
            b"q\n" + new_stream + b"\nQ\nq "
            + numbers.encode() + b" cm /" + name.encode() + b" Do Q\n"
        )
    elif action not in ("delete", "replace"):
        raise EditError("Unknown image action.")

    if action == "replace":
        try:
            pymupdf.Pixmap(data)
        except Exception as exc:
            raise EditError("Choose a PNG or JPG image.") from exc

    doc.update_stream(page.get_contents()[0], new_stream)
    if action == "replace":
        page.wrap_contents()
        page.insert_image(pymupdf.Rect(info["bbox"]), stream=data, keep_proportion=True)


# ---------------------------------------------------------------- figures

def edit_figure(doc, page, index, action, bbox=None):
    old = _item(figure_boxes(page), index)
    area = old + (-2, -2, 2, 2)

    if action == "delete":
        page.add_redact_annot(area, fill=False)
        page.apply_redactions(
            images=pymupdf.PDF_REDACT_IMAGE_NONE,
            graphics=pymupdf.PDF_REDACT_LINE_ART_REMOVE_IF_COVERED,
            text=pymupdf.PDF_REDACT_TEXT_NONE,
        )
        return
    if action != "move":
        raise EditError("Unknown figure action.")

    new = _rect(bbox)
    # Keep a copy (minus photos) to stamp the figure, labels included, as
    # vectors at its new position.
    source = pymupdf.open(stream=doc.tobytes(), filetype="pdf")
    copy = source[page.number]
    copy.add_redact_annot(copy.rect, fill=False)
    copy.apply_redactions(
        images=pymupdf.PDF_REDACT_IMAGE_REMOVE,
        graphics=pymupdf.PDF_REDACT_LINE_ART_NONE,
        text=pymupdf.PDF_REDACT_TEXT_NONE,
    )
    page.add_redact_annot(area, fill=False)
    page.apply_redactions(
        images=pymupdf.PDF_REDACT_IMAGE_NONE,
        graphics=pymupdf.PDF_REDACT_LINE_ART_REMOVE_IF_COVERED,
        text=pymupdf.PDF_REDACT_TEXT_REMOVE,
    )
    if not page.is_wrapped:
        page.wrap_contents()
    target = pymupdf.Rect(new.x0 - 2, new.y0 - 2, new.x1 + 2, new.y1 + 2)
    page.show_pdf_page(target, source, page.number, clip=area, keep_proportion=False)
    source.close()


def export(doc) -> bytes:
    out = io.BytesIO()
    doc.save(out, garbage=3, deflate=True)
    return out.getvalue()
