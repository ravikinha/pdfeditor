# PDF Editor — edit text in place, keeping the original font, size & position

A local web tool that lets you click any text in a PDF and edit it. The new
text is drawn at the **same baseline, same size and same colour**, using the
**original embedded font re-extracted from the PDF** so the result is
pixel-identical wherever possible.

Built with **Python + PyMuPDF** (PDF engine) and **Flask** (local UI).

## How it works

1. **Extract** — every text span is read with its exact geometry (`bbox`,
   baseline `origin`), font name, size and colour.
2. **Re-embed font** — the page's embedded font programs are pulled out with
   `extract_font()` and re-embedded with `insert_font()`. The edited text uses
   the *original* font, so glyphs match exactly.
3. **Redact + redraw** — the original text is removed with a redaction filled
   with a colour *sampled from the surrounding background*, then the new text is
   drawn at the original baseline and size.
4. **Graceful fallback** — if the embedded font is a subset that doesn't contain
   a character you just typed (or it's a Type3/bitmap font that can't be
   re-embedded), the closest standard font is used, matched on weight/style.

## Run it

```bash
cd pdfeditor
python3 -m venv venv
source venv/bin/activate          # Windows: venv\Scripts\activate
pip install -r requirements.txt
python app.py
```

Then open **http://127.0.0.1:5050** in your browser.
(On macOS port 5000 is taken by AirPlay Receiver, so this app uses 5050. Set
the `PORT` env var to change it.)

- **Open PDF** (or drag a file onto the window)
- **Click any line of text** → an editable box appears exactly over it
- Type your change → **Enter** to confirm, **Esc** to cancel
- **Apply edits** bakes the changes into the PDF (the page re-renders so you see
  the real result)
- **Download** saves the edited PDF

Arrow keys / the pager change pages; **+ / −** zoom.

## Honest limitations

PDFs store positioned glyphs, not editable paragraphs, so some things are
fundamentally hard:

- **Longer text doesn't reflow** the text after it — it keeps the original size
  and extends naturally to the right. (Same-size editing is the design goal.)
- **Text over a photo/gradient** is covered with the nearest sampled solid
  colour, not true inpainting.
- **Type3 / bitmap fonts** can't be re-embedded; those use a best-match font.

## Project layout

```
app.py            Flask routes (open / render page / save / download)
pdf_engine.py     PyMuPDF core: extraction, font re-embed, redact + redraw
templates/        index.html
static/css|js     UI
```
# pdfeditor
