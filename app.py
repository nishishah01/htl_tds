"""TDS Builder: joins template, BOQ, make list and library TDS into one PDF.

Source files are never changed. Every upload or library pick is copied into
work/ under a random id. A PDF that passes the manual check is saved as a new
file in made_tds/, with a small .json beside it for the list on the home page.
"""
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import webbrowser
import zipfile
from pathlib import Path

import pypdfium2 as pdfium
from flask import Flask, abort, jsonify, request, send_file, send_from_directory
from PIL import Image, ImageOps
from pypdf import PdfReader, PdfWriter
from pypdf.generic import ArrayObject, NameObject
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

import auth

ROOT = Path(__file__).resolve().parent
LIBRARY = Path(os.environ.get("TDS_LIBRARY", ROOT / "tds_library")).resolve()
TEMPLATES = Path(os.environ.get("TDS_TEMPLATES", ROOT / "template_library")).resolve()
TEMPLATE_TYPES = ("Consultant", "Customer", "HTL format")
WORK = Path(os.environ.get("TDS_WORK", ROOT / "work")).resolve()
MADE = Path(os.environ.get("TDS_MADE", ROOT / "made_tds")).resolve()
WORK.mkdir(parents=True, exist_ok=True)
ADDED = LIBRARY / "added_makes.json"  # products and makes added from the library page
SOURCES = MADE / "sources"  # copies of the parts, so a finished TDS can be edited later
SOURCES.mkdir(parents=True, exist_ok=True)
A4 = (595.28, 841.89)
LETTER = (612, 792)  # HTL's existing separator pages use this size
KEEP_HOURS = 24
IMAGES = {".png", ".jpg", ".jpeg"}
OFFICE = {".doc", ".docx", ".xls", ".xlsx"}
SECTIONS = ("template", "boq", "make", "tds")

pdfmetrics.registerFont(TTFont("Separator", str(ROOT / "fonts/FiraSans-Regular.ttf")))
pdfmetrics.registerFont(TTFont("Fill", str(ROOT / "fonts/FiraSans-Regular.ttf")))

app = Flask(__name__, static_folder=None)
app.config["MAX_CONTENT_LENGTH"] = 200 * 1024 * 1024
app.json.sort_keys = False  # keep the order the library is sorted in
auth.init(app)
library_lock = threading.Lock()
pdfium_lock = threading.Lock()  # PDFium is not thread-safe


class UserError(Exception):
    """A problem the user can fix; the message is shown as is."""


@app.errorhandler(UserError)
def user_error(e):
    return jsonify(error=str(e)), 400


@app.errorhandler(413)
def too_big(_):
    return jsonify(error="That file is larger than 200 MB."), 413


# ---------- working copies ----------

def work_path(doc_id):
    if not re.fullmatch(r"[0-9a-f]{32}", str(doc_id)):
        abort(404)
    path = WORK / f"{doc_id}.pdf"
    if not path.exists():
        path = SOURCES / f"{doc_id}.pdf"
    if not path.exists():
        raise UserError("A file from this session has expired. Please add it again.")
    return path


def clean_old_work():
    limit = time.time() - KEEP_HOURS * 3600
    for f in WORK.glob("*.pdf"):
        if re.fullmatch(r"[0-9a-f]{32}", f.stem) and f.stat().st_mtime < limit:
            f.unlink(missing_ok=True)


def office_to_pdf(data, ext):
    exe = shutil.which("soffice") or next(
        (p for p in (r"C:\Program Files\LibreOffice\program\soffice.exe",
                     r"C:\Program Files (x86)\LibreOffice\program\soffice.exe")
         if Path(p).exists()), None)
    if not exe:
        raise UserError("Word and Excel files need LibreOffice on the computer running this tool. "
                        "Or save the file as PDF and upload that.")
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / f"in{ext}"
        src.write_bytes(data)
        try:
            subprocess.run([exe, f"-env:UserInstallation={(Path(tmp) / 'profile').as_uri()}",
                            "--headless", "--convert-to", "pdf", "--outdir", tmp, str(src)],
                           capture_output=True, timeout=120)
        except subprocess.TimeoutExpired:
            pass
        out = Path(tmp) / "in.pdf"
        if not out.exists():
            raise UserError("This file could not be converted. Save it as PDF and upload that.")
        return out.read_bytes()


def image_to_pdf(data):
    try:
        img = ImageOps.exif_transpose(Image.open(io.BytesIO(data))).convert("RGB")
    except Exception:
        raise UserError("This image could not be opened.")
    w, h = (A4[1], A4[0]) if img.width > img.height else A4
    scale = min(w / img.width, h / img.height)
    iw, ih = img.width * scale, img.height * scale
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(w, h))
    from reportlab.lib.utils import ImageReader
    c.drawImage(ImageReader(img), (w - iw) / 2, (h - ih) / 2, iw, ih)
    c.save()
    return buf.getvalue()


def form_boxes(page, index):
    """Turn a page's fillable text fields into boxes the user can type in."""
    left, top = float(page.cropbox.left), float(page.cropbox.top)
    boxes, keep = [], ArrayObject()
    for ref in page.get("/Annots") or []:
        a = ref.get_object()
        parent = a["/Parent"].get_object() if "/Parent" in a else {}
        kind = a.get("/FT") or parent.get("/FT")
        if a.get("/Subtype") == "/Widget" and kind == "/Tx":
            x0, y0, x1, y1 = (float(v) for v in a["/Rect"])
            x0, x1, y0, y1 = min(x0, x1), max(x0, x1), min(y0, y1), max(y0, y1)
            size = max(6, min(11, (y1 - y0) * 0.7))
            value = a.get("/V") or parent.get("/V") or ""
            multi = y1 - y0 > 30
            y = top - y1 + (2 if multi else (y1 - y0 - size * 1.2) / 2)
            boxes.append(dict(type="text", page=index, x=x0 - left + 2, y=y, size=round(size, 1),
                              text=str(value), hint=str(a.get("/TU") or parent.get("/TU") or a.get("/T") or parent.get("/T") or "")))
        else:
            keep.append(ref)
    if boxes:
        page[NameObject("/Annots")] = keep
    return boxes


def as_pdf(data, name):
    ext = Path(name).suffix.lower()
    if ext in IMAGES:
        return image_to_pdf(data)
    if ext in OFFICE:
        return office_to_pdf(data, ext)
    if ext != ".pdf":
        raise UserError("Use a PDF, Word, Excel, JPG or PNG file.")
    return data


def store(data, name, template=False):
    """Save a normalised working copy and describe it to the browser."""
    data = as_pdf(data, name)
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted and not reader.decrypt(""):
            raise UserError("This PDF needs a password. Remove the password and upload it again.")
        writer = PdfWriter(clone_from=reader)
        fields = []
        for i, page in enumerate(writer.pages):
            if template and not page.rotation:
                fields += form_boxes(page, i)
        sizes = []
        for page in writer.pages:
            w, h = float(page.cropbox.width), float(page.cropbox.height)
            sizes.append([h, w] if page.rotation % 180 else [w, h])
        if not sizes:
            raise UserError("This PDF has no pages.")
        doc_id = uuid.uuid4().hex
        with open(WORK / f"{doc_id}.pdf", "wb") as f:
            writer.write(f)
    except UserError:
        raise
    except Exception:
        app.logger.exception("Could not read %s", name)
        raise UserError("This PDF could not be read. It may be damaged.")
    return dict(id=doc_id, name=name, pages=sizes, fields=fields)


# ---------- library: tds_library/<Product type>/<Make>/<file>.pdf ----------

def folders(path):
    return sorted((p for p in path.iterdir() if p.is_dir() and not p.name.startswith((".", "_"))),
                  key=lambda p: p.name.lower()) if path.is_dir() else []


def read_makes(path):
    try:
        return json.loads(path.read_text("utf-8")) if path.exists() else {}
    except ValueError:
        app.logger.error("Could not read %s", path)
        return {}


def match(name, names):
    """The existing spelling of a name, ignoring upper and lower case."""
    return next((n for n in names if n.lower() == str(name).lower()), None)


def library():
    """Every known product and make, with the TDS files found for each.

    Combines makes.json (the starting list), added_makes.json (what users add)
    and whatever folders exist, so a make can be listed before it has a file.
    """
    out = {}
    for listed in (read_makes(ROOT / "makes.json"), read_makes(ADDED)):
        for product, makes in listed.items():
            known = out.setdefault(match(product, out) or product, {})
            for make in makes:
                known.setdefault(match(make, known) or make, [])
    for product in folders(LIBRARY):
        known = out.setdefault(match(product.name, out) or product.name, {})
        for make in folders(product):
            known.setdefault(match(make.name, known) or make.name, []).extend(sorted(
                (f.relative_to(make).as_posix() for f in make.rglob("*")
                 if f.is_file() and f.suffix.lower() == ".pdf"), key=str.lower))
    return {p: dict(sorted(m.items(), key=lambda x: x[0].lower()))
            for p, m in sorted(out.items(), key=lambda x: (x[0].startswith("SAMPLE"), x[0].lower()))}


def clean_name(text, limit=50):
    """A name that is safe to use as a folder on Windows."""
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "-", str(text or ""))
    name = re.sub(r"\s+", " ", name).strip(" .-_")
    if not name:
        raise UserError("Type a name first.")
    if len(name) > limit:
        raise UserError(f"Keep the name under {limit} characters.")
    if re.fullmatch(r"(?i)con|prn|aux|nul|com\d|lpt\d", name):
        raise UserError("Windows does not allow that name. Try another.")
    return name


@app.post("/api/library/make")
def api_add_make():
    b = request.get_json(force=True)
    product, make = clean_name(b.get("product")), clean_name(b.get("make"))
    with library_lock:
        lib = library()
        product = match(product, lib) or product
        found = match(make, lib.get(product, {}))
        if found:
            raise UserError(f"{found} is already listed under {product}.")
        added = read_makes(ADDED)
        added.setdefault(product, []).append(make)
        LIBRARY.mkdir(parents=True, exist_ok=True)
        tmp = ADDED.with_suffix(".tmp")
        tmp.write_text(json.dumps(added, indent=1, ensure_ascii=False), "utf-8")
        os.replace(tmp, ADDED)
    return jsonify(product=product, make=make)


@app.post("/api/library/upload")
def api_add_tds():
    """Add a TDS to the library. An existing file is never replaced."""
    lib = library()
    product, make = request.form.get("product"), request.form.get("make")
    if make not in lib.get(product, {}):
        raise UserError("Choose a product type and make first.")
    f = request.files.get("file")
    if not f or not f.filename:
        raise UserError("Choose a file first.")
    if Path(f.filename).suffix.lower() != ".pdf":
        raise UserError("TDS files must be PDFs.")
    data = f.read()
    try:
        reader = PdfReader(io.BytesIO(data))
        usable = not (reader.is_encrypted and not reader.decrypt("")) and len(reader.pages) > 0
    except Exception:
        usable = False
    if not usable:
        raise UserError(f"{f.filename} could not be read. It may be damaged or need a password.")
    stem = clean_name(re.sub(r"(?i)\.pdf$", "", f.filename)[:60], 60)
    folder = LIBRARY / clean_name(product) / clean_name(make)
    with library_lock:
        folder.mkdir(parents=True, exist_ok=True)
        for old in folder.glob("*.pdf"):
            if old.stat().st_size == len(data) and old.read_bytes() == data:
                raise UserError(f"This TDS is already there, as {old.name}.")
        target, n = folder / f"{stem}.pdf", 2
        while target.exists():
            target, n = folder / f"{stem} ({n}).pdf", n + 1
        tmp = target.with_suffix(".tmp")
        try:
            tmp.write_bytes(data)
            os.replace(tmp, target)
        except OSError:
            tmp.unlink(missing_ok=True)
            raise UserError("The TDS could not be saved. The disk may be full.")
    return jsonify(file=target.name)


@app.get("/library")
def library_page():
    return send_from_directory(ROOT / "static", "library.html")


@app.get("/api/library")
def api_library():
    return jsonify(library())


@app.post("/api/library/pick")
def api_pick():
    b = request.get_json(force=True)
    product, make, name = b.get("product"), b.get("make"), b.get("file")
    if name not in library().get(product, {}).get(make, []):
        raise UserError("That TDS is no longer in the library. Refresh the page.")
    return jsonify(store((LIBRARY / product / make / name).read_bytes(), Path(name).name))


# ---------- templates: template_library/<Consultant, Customer or HTL format>/<name>.pdf ----------

def templates():
    out = {kind: [] for kind in TEMPLATE_TYPES}
    for folder in folders(TEMPLATES):
        out[match(folder.name, out) or folder.name] = sorted(
            (f.stem for f in folder.iterdir() if f.is_file() and f.suffix.lower() == ".pdf"), key=str.lower)
    return out


def template_path(kind, name):
    if name not in templates().get(kind, []):
        raise UserError("That template is no longer in the library. Refresh the page.")
    return TEMPLATES / kind / f"{name}.pdf"


@app.get("/templates")
def templates_page():
    return send_from_directory(ROOT / "static", "templates.html")


@app.get("/api/templates")
def api_templates():
    return jsonify(templates())


@app.get("/api/templates/file")
def api_template_file():
    path = template_path(request.args.get("type"), request.args.get("name"))
    return send_file(path, mimetype="application/pdf", download_name=path.name)


@app.post("/api/templates/pick")
def api_template_pick():
    b = request.get_json(force=True)
    path = template_path(b.get("type"), b.get("name"))
    return jsonify(store(path.read_bytes(), path.name, template=True))


@app.post("/api/templates/upload")
def api_template_upload():
    """Add a template to the library. An existing one is never replaced."""
    kind = request.form.get("type")
    if kind not in templates():
        raise UserError("Choose who the template is from first.")
    f = request.files.get("file")
    if not f or not f.filename:
        raise UserError("Choose a file first.")
    name = clean_name(request.form.get("name"), 60)
    data = as_pdf(f.read(), f.filename)
    try:
        reader = PdfReader(io.BytesIO(data))
        if (reader.is_encrypted and not reader.decrypt("")) or not len(reader.pages):
            raise ValueError
        writer = PdfWriter()
        writer.append(reader, pages=(0, 1) if request.form.get("first") == "1" else None, import_outline=False)
        buf = io.BytesIO()
        writer.write(buf)
    except Exception:
        raise UserError(f"{f.filename} could not be read. It may be damaged or need a password.")
    with library_lock:
        if match(name, templates()[kind]):
            raise UserError(f"There is already a {kind} template called {name}. Use another name.")
        target = TEMPLATES / kind / f"{name}.pdf"
        tmp = target.with_name("uploading.tmp")
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_bytes(buf.getvalue())
            os.replace(tmp, target)
        except OSError:
            tmp.unlink(missing_ok=True)
            raise UserError("The template could not be saved. The disk may be full.")
    return jsonify(type=kind, name=name)


# ---------- uploads and previews ----------

@app.post("/api/upload/<section>")
def api_upload(section):
    if section not in SECTIONS:
        abort(404)
    f = request.files.get("file")
    if not f or not f.filename:
        raise UserError("Choose a file first.")
    return jsonify(store(f.read(), f.filename, template=section == "template"))


@app.get("/api/page/<doc_id>/<int:n>.png")
def api_page(doc_id, n):
    path = work_path(doc_id)
    with pdfium_lock:
        doc = pdfium.PdfDocument(path)
        try:
            if n >= len(doc):
                abort(404)
            doc.init_forms()
            page = doc[n]
            scale = min(1400 / max(page.get_width(), 1), 4)
            img = page.render(scale=scale, may_draw_forms=True).to_pil().convert("RGB")
        finally:
            doc.close()
    buf = io.BytesIO()
    img.save(buf, "PNG", compress_level=1)
    buf.seek(0)
    resp = send_file(buf, "image/png")
    resp.headers["Cache-Control"] = "private, max-age=86400"
    return resp


# ---------- final PDF ----------

def separator_pdf(title):
    w, h = LETTER
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=LETTER)
    c.setStrokeColorRGB(0.15, 0.2, 0.42)
    c.setLineWidth(2)
    c.rect(w * .06, h * .054, w * .88, h * .892)
    size = 36
    while size > 10 and pdfmetrics.stringWidth(title, "Separator", size) > w * .8:
        size -= 1
    c.setFont("Separator", size)
    c.drawCentredString(w / 2, h * .53, title)
    c.save()
    buf.seek(0)
    return PdfReader(buf)


def stamp(page, marks):
    """Draw the user's marks onto a page. Coordinates are from the top left as displayed."""
    pw, ph = float(page.cropbox.width), float(page.cropbox.height)
    turn = page.rotation % 360
    w, h = (ph, pw) if turn % 180 else (pw, ph)
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(w, h))
    # Highlights first, so text is never tinted by them
    for m in sorted(marks, key=lambda m: m["type"] != "highlight"):
        x, y = float(m["x"]), h - float(m["y"])
        c.saveState()
        if m["type"] in ("highlight", "box"):
            mw, mh = float(m["w"]), float(m["h"])
            if m["type"] == "highlight":
                c.setBlendMode("Multiply")
                c.setFillColorRGB(1, .93, 0)
                c.rect(x, y - mh, mw, mh, stroke=0, fill=1)
            else:
                c.setStrokeColorRGB(.15, .2, .42)
                c.setLineWidth(1.5)
                c.rect(x, y - mh, mw, mh)
        else:
            size = float(m["size"])
            lines = [t.replace("\t", "    ") for t in str(m["text"]).split("\n")]
            if m["type"] == "remark":
                tw = max(pdfmetrics.stringWidth(t, "Fill", size) for t in lines)
                c.setFillColorRGB(1, .82, 0)
                c.setLineWidth(.75)
                c.rect(x - 4, y - size * 1.2 * len(lines) - 4, tw + 8, size * 1.2 * len(lines) + 8, fill=1)
                c.setFillColorRGB(0, 0, 0)
            c.setFont("Fill", size)
            y -= size * 0.935  # first baseline inside the browser's 1.2 line box
            for t in lines:
                c.drawString(x, y, t)
                y -= size * 1.2
        c.restoreState()
    c.save()
    buf.seek(0)
    a, b, cc, d, e, f = {0: (1, 0, 0, 1, 0, 0), 90: (0, 1, -1, 0, pw, 0),
                         180: (-1, 0, 0, -1, pw, ph), 270: (0, -1, 1, 0, 0, ph)}[turn]
    page.merge_transformed_page(PdfReader(buf).pages[0],
                                (a, b, cc, d, e + float(page.cropbox.left), f + float(page.cropbox.bottom)))


@app.post("/api/build")
def api_build():
    """Body: {parts: [{separator: title} | {id, pages: [n], boxes: [...]}]} in final order."""
    parts = request.get_json(force=True).get("parts") or []
    writer = PdfWriter()
    for part in parts:
        if "separator" in part:
            title = str(part["separator"]).strip()[:120]
            if title:
                writer.append(separator_pdf(title), import_outline=False)
            continue
        reader = PdfReader(work_path(part["id"]))
        pages = [int(n) for n in part["pages"]]
        if any(n < 0 or n >= len(reader.pages) for n in pages):
            raise UserError("The page list is out of date. Refresh and try again.")
        if not pages:
            continue
        start = len(writer.pages)
        writer.append(reader, pages=pages, import_outline=False)
        for offset, n in enumerate(pages):
            boxes = [b for b in part.get("boxes") or []
                     if b["page"] == n and (b["type"] in ("highlight", "box") or str(b["text"]).strip())]
            if boxes:
                stamp(writer.pages[start + offset], boxes)
    if not writer.pages:
        raise UserError("There are no pages to put in the PDF yet.")
    doc_id = uuid.uuid4().hex
    with open(WORK / f"{doc_id}.pdf", "wb") as f:
        writer.write(f)
    return jsonify(id=doc_id, count=len(writer.pages))


# ---------- finished TDS: made_tds/<id>.pdf + <id>.json ----------

def made_record(doc_id):
    if not re.fullmatch(r"[0-9a-f]{32}", str(doc_id)):
        abort(404)
    info, pdf = MADE / f"{doc_id}.json", MADE / f"{doc_id}.pdf"
    if not info.exists() or not pdf.exists():
        abort(404)
    return json.loads(info.read_text("utf-8")), pdf


@app.get("/api/made")
def api_made():
    out = []
    for f in MADE.glob("*.json"):
        try:
            r = made_record(f.stem)[0]
            r["editable"] = bool(r.pop("state", None))
            out.append(r)
        except Exception:
            app.logger.warning("Skipped unreadable record %s", f.name)
    return jsonify(sorted(out, key=lambda r: r["made"], reverse=True))


@app.post("/api/made/<doc_id>")
def api_save(doc_id):
    """Keep a checked PDF. Saving the same one again only updates its name."""
    b = request.get_json(force=True)
    name = re.sub(r"[^\w .()-]+", " ", str(b.get("name", ""))).strip(" .")[:150] or "TDS"
    pdf, info = MADE / f"{doc_id}.pdf", MADE / f"{doc_id}.json"
    if info.exists() and pdf.exists():
        record = made_record(doc_id)[0]
        record["name"] = name
    else:
        state = b.get("state") or {}
        parts = [d["id"] for k in SECTIONS for d in state.get(k) or []]
        try:
            for part in parts:
                src = work_path(part)
                if src.parent != SOURCES:
                    copy_safely(src, SOURCES / src.name)
            copy_safely(work_path(doc_id), pdf)
        except OSError:
            app.logger.exception("Could not save %s", doc_id)
            raise UserError("The PDF could not be saved. The disk may be full.")
        record = dict(id=doc_id, name=name, made=int(time.time()), pages=len(PdfReader(pdf).pages),
                      products=[str(p)[:200] for p in b.get("products") or []][:50], state=state)
    try:
        tmp = MADE / f"{doc_id}.json.tmp"
        tmp.write_text(json.dumps(record, ensure_ascii=False), "utf-8")
        os.replace(tmp, info)
    except OSError:
        raise UserError("The PDF could not be saved. The disk may be full.")
    return jsonify(id=doc_id, name=name)


def copy_safely(src, dst):
    """Copy under a temporary name first, so a full disk never leaves half a PDF."""
    tmp = dst.with_suffix(".tmp")
    try:
        shutil.copyfile(src, tmp)
        os.replace(tmp, dst)
    finally:
        tmp.unlink(missing_ok=True)


@app.get("/api/made/<doc_id>/state")
def api_state(doc_id):
    record = made_record(doc_id)[0]
    if not record.get("state"):
        raise UserError("This TDS was saved before editing was added, so it can't be reopened.")
    return jsonify(name=record["name"], state=record["state"])


@app.get("/api/made/<doc_id>.pdf")
def api_made_pdf(doc_id):
    record, pdf = made_record(doc_id)
    return send_file(pdf, "application/pdf", as_attachment="download" in request.args,
                     download_name=f"{record['name']}.pdf")


@app.get("/")
def home():
    return send_from_directory(ROOT / "static", "home.html")


@app.get("/new")
def builder():
    return send_from_directory(ROOT / "static", "index.html")


@app.get("/logo.png")
def logo():
    return send_from_directory(ROOT / "static", "logo.png")


@app.get("/fonts/<path:name>")
def fonts(name):
    return send_from_directory(ROOT / "fonts", name)


def unpack_updates():
    """Adds the PDFs in update zips to the two libraries. Existing files are never replaced."""
    places = {"tds_library": (LIBRARY, 4), "template_library": (TEMPLATES, 3)}
    for pack in sorted([*ROOT.glob("TDS library update *.zip"), *ROOT.glob("Template library update*.zip")]):
        added = 0
        try:
            with zipfile.ZipFile(pack) as z:
                for item in z.infolist():
                    parts = item.filename.split("/")
                    folder, depth = places.get(parts[0], (None, 0))
                    if len(parts) != depth or not parts[-1].lower().endswith(".pdf"):
                        continue
                    target = folder.joinpath(*parts[1:])
                    if target.exists() or not target.resolve().is_relative_to(folder):
                        continue
                    if not added:
                        print(f"Adding files from {pack.name}. Please wait.", flush=True)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    part = target.with_name("unpacking.tmp")
                    try:
                        part.write_bytes(z.read(item))
                        part.replace(target)
                    finally:
                        part.unlink(missing_ok=True)
                    added += 1
            print(f"{pack.name}: {added} new files added. You can delete this zip now.", flush=True)
        except (OSError, zipfile.BadZipFile) as e:
            print(f"{pack.name}: stopped after {added} files ({e}). "
                  "If the disk is full, free some space and run start.bat again.", flush=True)


if __name__ == "__main__":
    if "--reset-admin" in sys.argv:
        auth.reset_admin()
        sys.exit()
    from waitress import serve
    clean_old_work()
    unpack_updates()
    host, port = os.environ.get("TDS_HOST", "127.0.0.1"), int(os.environ.get("TDS_PORT", "8090"))
    print(f"TDS Builder is running at http://localhost:{port}  (close this window to stop it)")
    if host == "127.0.0.1" and not os.environ.get("TDS_NO_BROWSER"):
        threading.Timer(1, lambda: webbrowser.open(f"http://localhost:{port}")).start()
    serve(app, host=host, port=port, threads=8)
