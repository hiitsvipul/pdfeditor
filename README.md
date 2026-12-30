# PDF Editor

Edit the text, images and figures already inside a PDF, in your browser.

## Run it
You need Python 3.10 or newer. In this folder:

    python -m venv .venv
    .venv\Scripts\activate          (Windows)
    source .venv/bin/activate       (Mac or Linux)
    pip install -r requirements.txt
    python app.py

Open http://127.0.0.1:5000 and choose a PDF. `sample.pdf` is included for testing.

## What it does
- Text: click to rewrite, resize, recolour or delete. Add new text.
- Drag text, images and figures to move them. Blue dashed lines show the edges,
  pink lines show alignment with other items and the page, and a label shows
  position and size. Shift: straight line. Alt: no snapping. Esc: cancel.
  On a touch screen, tap to select first, then drag.
- All pages are shown in one scrolling view and load as you reach them.
- Images: move, resize, replace or delete.
- Figures (vector charts and drawings): move, resize or delete.
- Undo (15 steps) and download.
- Light and dark themes, page thumbnails, zoom, drag a file in to open it.
- Shortcuts: T, I, F, A switch tools, Del deletes the selection, Ctrl+Z undoes.

## Current limits
- Text is edited one run at a time. Paragraphs do not reflow.
- The original font is kept when possible. A lookalike is used when the PDF's
  font does not contain the new characters. The app tells you which happened.
- Scanned pages need OCR, which is not included.
- Hindi, Marathi and other Indian scripts, and Arabic, are not supported for new text.
- Moving a figure also takes text lying on it, and can clip text that only
  partly overlaps. Check the result and use Undo if needed.
- Password-protected PDFs are refused. Editing a signed PDF breaks its signature.
- Deleted or replaced content may remain recoverable inside the file.
  Do not use this to redact secrets.

## Before you sell it
1. **Licence:** PyMuPDF is AGPL. For a closed-source paid service, buy a
   commercial licence from Artifex or change the engine. Check this early.
2. **This is a prototype:** files are held in memory and there are no accounts.
   Add login, per-user storage, automatic file deletion, rate limits, HTTPS and
   a production server before putting it online.
3. **Subscriptions:** add them after login, for example with Razorpay, and check
   the user's plan on the server for each paid action.

## Files
- `engine.py`: PDF editing logic
- `app.py`: web server
- `static/index.html`: the interface
- `make_sample.py`: creates `sample.pdf`
"# pdfeditor" 
