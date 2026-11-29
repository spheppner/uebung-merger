"""Weißraum um Ausschnitte automatisch abschneiden (nur pymupdf, ohne numpy)."""

from __future__ import annotations

from dataclasses import replace

import pymupdf

from .model import Clip, Pair, Side

TARGET_PX = 1600  # Auflösung der Analyse: längste Seite des Ausschnitts in Pixeln
MAX_ZOOM = 3.0
INK_DELTA = 64  # so viel heller/dunkler als der Hintergrund (von 255) zählt als Inhalt
MIN_RUN = 3  # so viele Inhalts-Pixel braucht eine Zeile/Spalte (Staub zählt nicht)
PAD_PT = 4.0  # Luft, die um den Inhalt stehen bleibt
MIN_SIZE_PT = 12.0  # kleiner wird ein Ausschnitt nie (z. B. wenn nur ein Punkt übrig ist)

TrimCache = dict[tuple[int, int, tuple[float, ...]], pymupdf.Rect]


def _background(samples: bytes, w: int, h: int) -> int:
    """Hintergrundhelligkeit: Median des äußeren Pixelrahmens."""
    border = samples[:w] + samples[-w:] + samples[::w] + samples[w - 1 :: w]
    return sorted(border)[len(border) // 2]


def _extent(counts: list[int]) -> tuple[int, int] | None:
    """Erster und letzter Index (letzter exklusiv) mit genug Inhalt."""
    hits = [i for i, n in enumerate(counts) if n >= MIN_RUN]
    return (hits[0], hits[-1] + 1) if hits else None


def content_rect(doc: pymupdf.Document, page: int, rect: pymupdf.Rect) -> pymupdf.Rect:
    """Kleinstes Rechteck in `rect`, das allen sichtbaren Inhalt samt Luft enthält.

    Als Inhalt gilt alles, was sich deutlich vom Hintergrund unterscheidet
    (dunkel auf hell wie hell auf dunkel). Blasse Karolinien und einzelne
    Staubpixel zählen nicht. Ist nichts zu finden, bleibt `rect` unverändert.
    """
    rect = pymupdf.Rect(rect)
    if rect.is_empty or rect.is_infinite:
        return rect
    zoom = min(MAX_ZOOM, TARGET_PX / max(rect.width, rect.height))
    pix = doc[page].get_pixmap(
        matrix=pymupdf.Matrix(zoom, zoom),
        clip=rect,
        colorspace=pymupdf.csGRAY,
        alpha=False,
    )
    w, h = pix.width, pix.height
    if w < 2 or h < 2:
        return rect
    samples = bytes(pix.samples)
    bg = _background(samples, w, h)
    table = bytes(1 if abs(v - bg) > INK_DELTA else 0 for v in range(256))
    mask = samples.translate(table)
    rows = _extent([mask.count(1, y * w, (y + 1) * w) for y in range(h)])
    cols = _extent([mask[x::w].count(1) for x in range(w)])
    if rows is None or cols is None:
        return rect

    sx, sy = rect.width / w, rect.height / h  # Punkte pro Pixel
    x0, x1 = rect.x0 + cols[0] * sx, rect.x0 + cols[1] * sx
    y0, y1 = rect.y0 + rows[0] * sy, rect.y0 + rows[1] * sy
    x0, x1 = _grow(x0, x1, PAD_PT, rect.x0, rect.x1)
    y0, y1 = _grow(y0, y1, PAD_PT, rect.y0, rect.y1)
    return pymupdf.Rect(x0, y0, x1, y1)


def _grow(lo: float, hi: float, pad: float, min_lo: float, max_hi: float) -> tuple[float, float]:
    """Vergrößert [lo, hi] um `pad`, mindestens auf MIN_SIZE_PT, innerhalb der Grenzen."""
    lo, hi = lo - pad, hi + pad
    short = MIN_SIZE_PT - (hi - lo)
    if short > 0:
        lo, hi = lo - short / 2, hi + short / 2
    return max(min_lo, lo), min(max_hi, hi)


def trim_clip(
    doc: pymupdf.Document, clip: Clip, cache: TrimCache | None = None
) -> Clip:
    """Gibt den Ausschnitt ohne umgebenden Weißraum zurück."""
    key = (id(doc), clip.page, tuple(clip.rect))
    if cache is not None and key in cache:
        rect = cache[key]
    else:
        rect = content_rect(doc, clip.page, clip.rect)
        if cache is not None:
            cache[key] = rect
    return replace(clip, rect=rect)


def trim_pairs(
    pairs: list[Pair],
    docs: dict[Side, pymupdf.Document | None],
    cache: TrimCache | None = None,
) -> list[Pair]:
    """Kopie der Aufgaben, deren Ausschnitte (Angabe und Lösung) zugeschnitten sind."""
    out: list[Pair] = []
    for pair in pairs:
        sides = {}
        for side in Side:
            doc = docs[side]
            clips = pair.clips(side)
            sides[side] = (
                clips if doc is None else [trim_clip(doc, c, cache) for c in clips]
            )
        out.append(replace(pair, angabe=sides[Side.ANGABE], loesung=sides[Side.LOESUNG]))
    return out
