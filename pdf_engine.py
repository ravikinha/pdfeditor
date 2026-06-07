"""
pdf_engine.py
=============
Core PDF text-editing engine built on PyMuPDF (fitz).

Design goals
------------
* Extract every text span with its exact geometry, font, size and colour.
* When the user edits a span, redraw the new text:
    - at the *same baseline* and *same size*,
    - using the *original embedded font* re-extracted from the PDF
      (pixel-identical) whenever the font program can be re-embedded and
      actually covers the new characters,
    - falling back to the closest standard font (matched on weight/style)
      only when the embedded subset cannot render a new glyph.
* Cover the old text with a fill sampled from the surrounding background so
  the edit blends in instead of leaving a white box.

Limitations (documented honestly):
* PDFs store glyphs, not paragraphs. Making text *longer* cannot reflow the
  surrounding text — the new run keeps the original size and extends naturally.
* Text painted on top of a photographic background is covered with the nearest
  sampled solid colour, not true inpainting.
* Type3 / bitmap fonts cannot be re-embedded; those spans use a best-match font.
"""

from __future__ import annotations

import io
import base64
from collections import Counter
from dataclasses import dataclass, field
from typing import Optional

import fitz  # PyMuPDF


# --------------------------------------------------------------------------- #
#  Style flag helpers (PyMuPDF span "flags" bitfield)
# --------------------------------------------------------------------------- #
FLAG_SUPERSCRIPT = 1 << 0
FLAG_ITALIC = 1 << 1
FLAG_SERIF = 1 << 2
FLAG_MONO = 1 << 3
FLAG_BOLD = 1 << 4


def _is_bold(flags: int, font_name: str) -> bool:
    if flags & FLAG_BOLD:
        return True
    low = font_name.lower()
    return any(k in low for k in ("bold", "black", "heavy", "semibold", "demi"))


def _is_italic(flags: int, font_name: str) -> bool:
    if flags & FLAG_ITALIC:
        return True
    low = font_name.lower()
    return "italic" in low or "oblique" in low


def _is_serif(flags: int, font_name: str) -> bool:
    if flags & FLAG_SERIF:
        return True
    low = font_name.lower()
    return any(k in low for k in ("times", "serif", "georgia", "garamond", "minion"))


def _is_mono(flags: int, font_name: str) -> bool:
    if flags & FLAG_MONO:
        return True
    low = font_name.lower()
    return any(k in low for k in ("mono", "courier", "consol"))


def _standard_fallback(flags: int, font_name: str) -> str:
    """Pick the closest PyMuPDF base-14 font for a span's style."""
    bold = _is_bold(flags, font_name)
    italic = _is_italic(flags, font_name)
    if _is_mono(flags, font_name):
        if bold and italic:
            return "cobi"
        if bold:
            return "cobo"
        if italic:
            return "coit"
        return "cour"
    if _is_serif(flags, font_name):
        if bold and italic:
            return "tibi"
        if bold:
            return "tibo"
        if italic:
            return "tiit"
        return "tiro"
    # default: Helvetica family
    if bold and italic:
        return "hebi"
    if bold:
        return "hebo"
    if italic:
        return "heit"
    return "helv"


# --------------------------------------------------------------------------- #
#  Document session
# --------------------------------------------------------------------------- #
@dataclass
class FontEntry:
    """A re-embeddable font program extracted from the source PDF."""
    xref: int
    ext: str
    basefont: str
    buffer: bytes
    fitz_font: Optional["fitz.Font"] = None
    codepoints: set = field(default_factory=set)


class PdfDocument:
    """Wraps a single open PDF and caches its extractable fonts per page."""

    def __init__(self, data: bytes):
        self.doc = fitz.open(stream=data, filetype="pdf")
        # cache of page_no -> {basefont_lower: FontEntry}
        self._font_cache: dict[int, dict[str, FontEntry]] = {}

    # ----------------------------- info ----------------------------------- #
    @property
    def page_count(self) -> int:
        return self.doc.page_count

    # --------------------------- font handling ---------------------------- #
    def _page_fonts(self, page_no: int) -> dict[str, FontEntry]:
        """Extract & cache all re-embeddable fonts used on a page."""
        if page_no in self._font_cache:
            return self._font_cache[page_no]

        entries: dict[str, FontEntry] = {}
        page = self.doc[page_no]
        for f in page.get_fonts(full=True):
            xref = f[0]
            ext = f[1]
            basefont = f[3] or ""
            if ext not in ("ttf", "otf", "cff", "woff", "woff2"):
                # Type1/Type3/bitmap fonts are not reliably re-embeddable here.
                continue
            try:
                _, real_ext, _, buffer = self.doc.extract_font(xref)
            except Exception:
                continue
            if not buffer:
                continue
            try:
                ff = fitz.Font(fontbuffer=buffer)
                cps = set(ff.valid_codepoints())
            except Exception:
                ff, cps = None, set()

            entry = FontEntry(
                xref=xref,
                ext=real_ext or ext,
                basefont=basefont,
                buffer=buffer,
                fitz_font=ff,
                codepoints=cps,
            )
            # index by the bare base-font name (strip subset prefix "ABCDEF+")
            key = _normalize_font_key(basefont)
            entries[key] = entry

        self._font_cache[page_no] = entries
        return entries

    def _match_font(self, page_no: int, span_font: str) -> Optional[FontEntry]:
        fonts = self._page_fonts(page_no)
        if not fonts:
            return None
        key = _normalize_font_key(span_font)
        if key in fonts:
            return fonts[key]
        # match on the "core" name (foundry suffixes & 'regular' stripped),
        # while keeping weight/style so Bold isn't matched to Regular
        span_core = _font_core(span_font)
        for v in fonts.values():
            if span_core and span_core == _font_core(v.basefont):
                return v
        # loose contains-match (handles minor naming differences)
        for k, v in fonts.items():
            if key and (key in k or k in key):
                return v
        # last resort: a page with a single embeddable font almost certainly
        # uses it for this span (very common in single-font documents)
        if len(fonts) == 1:
            return next(iter(fonts.values()))
        return None

    # --------------------------- extraction ------------------------------- #
    def render_page(self, page_no: int, dpi: int = 150) -> dict:
        """
        Render a page to a PNG (base64) and return all editable text spans
        with geometry expressed in *image pixels* at the given dpi.
        """
        page = self.doc[page_no]
        zoom = dpi / 72.0
        matrix = fitz.Matrix(zoom, zoom)
        pix = page.get_pixmap(matrix=matrix, alpha=False)
        png_b64 = base64.b64encode(pix.tobytes("png")).decode("ascii")

        spans = []
        raw = page.get_text("dict")
        for b_idx, block in enumerate(raw.get("blocks", [])):
            if block.get("type", 0) != 0:
                continue  # skip image blocks
            for l_idx, line in enumerate(block.get("lines", [])):
                for s_idx, span in enumerate(line.get("spans", [])):
                    text = span.get("text", "")
                    if text == "":
                        continue
                    bbox = span["bbox"]  # points
                    origin = span.get("origin", (bbox[0], bbox[3]))
                    color_int = span.get("color", 0)
                    rgb = fitz.sRGB_to_rgb(color_int)  # (r,g,b) 0-255
                    flags = span.get("flags", 0)
                    font_name = span.get("font", "")
                    match = self._match_font(page_no, font_name)

                    span_id = f"{page_no}-{b_idx}-{l_idx}-{s_idx}"
                    spans.append({
                        "id": span_id,
                        "page": page_no,
                        "text": text,
                        # geometry in image pixels for the frontend overlay
                        "px": {
                            "x": bbox[0] * zoom,
                            "y": bbox[1] * zoom,
                            "w": (bbox[2] - bbox[0]) * zoom,
                            "h": (bbox[3] - bbox[1]) * zoom,
                        },
                        # raw PDF-point geometry used when re-drawing
                        "pdf": {
                            "bbox": list(bbox),
                            "origin": list(origin),
                            "size": span.get("size", 0),
                            "ascender": span.get("ascender", 0.8),
                            "descender": span.get("descender", -0.2),
                        },
                        "color": list(rgb),
                        "color_css": f"rgb({rgb[0]},{rgb[1]},{rgb[2]})",
                        "font": font_name,
                        "bold": _is_bold(flags, font_name),
                        "italic": _is_italic(flags, font_name),
                        "size_px": span.get("size", 0) * zoom,
                        "embeddable": match is not None,
                    })

        return {
            "page": page_no,
            "image": png_b64,
            "width_px": pix.width,
            "height_px": pix.height,
            "dpi": dpi,
            "zoom": zoom,
            "spans": spans,
        }

    # --------------------------- background ------------------------------- #
    def _sample_background(self, page, bbox, fallback=(255, 255, 255)) -> tuple:
        """
        Sample the most common pixel colour just *outside* the glyph band so a
        redaction fill blends into the page instead of leaving a white box.
        """
        try:
            zoom = 3.0
            m = fitz.Matrix(zoom, zoom)
            x0, y0, x1, y1 = bbox
            # a thin strip just above the text (usually clean background)
            pad = 2
            clip = fitz.Rect(x0 - pad, y0 - 3, x1 + pad, y0 - 0.5)
            if clip.is_empty or clip.width <= 0 or clip.height <= 0:
                clip = fitz.Rect(x0, y0, x1, y1)
            pix = page.get_pixmap(matrix=m, clip=clip, alpha=False)
            if pix.width == 0 or pix.height == 0:
                return fallback
            counts = Counter()
            n = pix.n  # bytes per pixel
            samples = pix.samples
            step = max(1, (pix.width * pix.height) // 400)
            for i in range(0, pix.width * pix.height, step):
                base = i * n
                px = (samples[base], samples[base + 1], samples[base + 2])
                counts[px] += 1
            if counts:
                return counts.most_common(1)[0][0]
        except Exception:
            pass
        return fallback

    # ----------------------------- editing -------------------------------- #
    def apply_edits(self, edits: list[dict]) -> None:
        """
        edits: list of dicts each containing
            page, pdf {bbox, origin, size, ascender, descender},
            color [r,g,b] (0-255), font, bold, italic, new_text
        Original text in the span bbox is removed and the new text re-drawn at
        the same baseline / size with the original (or best-match) font.
        """
        # group by page so redactions are applied once per page
        by_page: dict[int, list[dict]] = {}
        for e in edits:
            by_page.setdefault(int(e["page"]), []).append(e)

        for page_no, page_edits in by_page.items():
            page = self.doc[page_no]

            # 1) redact original text, filling with sampled background colour
            for e in page_edits:
                bbox = fitz.Rect(e["pdf"]["bbox"])
                bg = self._sample_background(page, e["pdf"]["bbox"])
                fill = (bg[0] / 255.0, bg[1] / 255.0, bg[2] / 255.0)
                # pad slightly so anti-aliased glyph edges are fully covered
                rect = bbox + (-0.5, -0.5, 0.5, 0.5)
                page.add_redact_annot(rect, fill=fill)
            page.apply_redactions(images=fitz.PDF_REDACT_IMAGE_NONE)

            # 2) draw the new text
            for e in page_edits:
                self._draw_text(page, page_no, e)

    def _draw_text(self, page, page_no: int, e: dict) -> None:
        new_text = e.get("new_text", "")
        if new_text == "":
            return  # pure deletion: redaction already cleared it

        pdf = e["pdf"]
        size = float(pdf["size"]) or 11.0
        origin = fitz.Point(pdf["origin"][0], pdf["origin"][1])
        color = tuple(c / 255.0 for c in e["color"])
        font_name = e.get("font", "")
        flags = (FLAG_BOLD if e.get("bold") else 0) | (FLAG_ITALIC if e.get("italic") else 0)

        match = self._match_font(page_no, font_name)
        use_embedded = False
        if match is not None and match.fitz_font is not None:
            # only reuse the embedded subset if it covers every new glyph
            needed = {ord(c) for c in new_text if c not in ("\n", "\r")}
            if needed.issubset(match.codepoints) or not match.codepoints:
                use_embedded = match.codepoints and needed.issubset(match.codepoints)

        if use_embedded:
            fontname = f"emb{match.xref}"
            try:
                page.insert_font(fontname=fontname, fontbuffer=match.buffer)
                page.insert_text(
                    origin, new_text,
                    fontname=fontname, fontsize=size, color=color,
                    render_mode=0,
                )
                return
            except Exception:
                pass  # fall through to standard font

        # fallback: closest base-14 font matched on weight/style
        fallback = _standard_fallback(flags, font_name)
        try:
            page.insert_text(
                origin, new_text,
                fontname=fallback, fontsize=size, color=color,
            )
        except Exception:
            page.insert_text(origin, new_text, fontname="helv",
                             fontsize=size, color=color)

    # ----------------------------- output --------------------------------- #
    def to_bytes(self) -> bytes:
        buf = io.BytesIO()
        # garbage=4 cleans up redacted/replaced objects, deflate compresses
        self.doc.save(buf, garbage=4, deflate=True)
        return buf.getvalue()

    def close(self):
        try:
            self.doc.close()
        except Exception:
            pass


def _normalize_font_key(name: str) -> str:
    """Strip the 6-letter subset prefix ('ABCDEF+Arial' -> 'arial')."""
    if not name:
        return ""
    if "+" in name and len(name.split("+", 1)[0]) == 6:
        name = name.split("+", 1)[1]
    return name.lower().strip()


# foundry / format suffixes that don't identify the typeface itself
_FOUNDRY_SUFFIXES = ("psmt", "mt", "ms", "ps", "std", "pro", "ot")
# 'regular'/'roman' carry no weight information
_NEUTRAL_TOKENS = ("regular", "roman", "book", "normal")


def _font_core(name: str) -> str:
    """
    Reduce a font name to a comparable core that keeps weight/style but drops
    subset prefixes, punctuation, foundry suffixes and 'regular'-type tokens.
    'ArialMT' -> 'arial';  'Arial Regular' -> 'arial';  'Arial-BoldMT' -> 'arialbold'
    """
    n = _normalize_font_key(name)
    for tok in _NEUTRAL_TOKENS:
        n = n.replace(tok, "")
    n = "".join(ch for ch in n if ch.isalnum())
    for suf in _FOUNDRY_SUFFIXES:
        if n.endswith(suf) and len(n) > len(suf) + 2:
            n = n[: -len(suf)]
            break
    return n
