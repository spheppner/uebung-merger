"""Layout der Aufgaben auf A4-Querformat-Seiten."""

from __future__ import annotations

from dataclasses import dataclass, replace

import pymupdf

from .constants import MM
from .documents import is_raster_clip
from .model import Arrangement, Clip, Pair, Side
from .options import LayoutOptions, ScanFilter
from .scan import HAVE_CV, FilterCache, filtered_clip_png, raster_clip_jpeg


@dataclass
class _Piece:
    clip: Clip
    height: float  # Höhe bei der Referenzbreite, mit der _stack gerufen wurde
    rotated: bool  # um 90° gegen den Uhrzeigersinn gedreht platzieren


def _stack(
    clips: list[Clip], width: float, opt: LayoutOptions
) -> tuple[list[_Piece], float]:
    """Ausschnitte einer Seite untereinander, jeweils auf die gegebene Breite."""
    pieces: list[_Piece] = []
    for c in clips:
        cw, ch = (
            (c.rect.height, c.rect.width) if c.rotate else (c.rect.width, c.rect.height)
        )
        pieces.append(_Piece(c, ch * width / cw, c.rotate))
    total = sum(p.height for p in pieces) + opt.piece_gap_pt * max(0, len(pieces) - 1)
    return pieces, total


@dataclass(frozen=True)
class _Geometry:
    w: float
    h: float
    m: float
    col_w: float  # Breite einer Spalte (nebeneinander)
    full_w: float  # nutzbare Seitenbreite (untereinander)
    usable_h: float

    @staticmethod
    def of(opt: LayoutOptions) -> _Geometry:
        page = pymupdf.paper_rect("a4-l")
        m = opt.margin_mm * MM
        return _Geometry(
            page.width,
            page.height,
            m,
            page.width / 2 - m - opt.gutter_pt,
            page.width - 2 * m,
            page.height - 2 * m,
        )


@dataclass
class _Placed:
    side: Side
    piece: _Piece
    rect: pymupdf.Rect  # relativ zur Oberkante der Zeile


@dataclass
class _Row:
    placed: list[_Placed]
    height: float
    two_columns: bool  # nur dann läuft die Mittellinie durch
    divider: tuple[float, float, float] | None = None  # (x0, x1, y) Angabe/Lösung
    mid_x: float | None = None  # Mittellinie abseits der Seitenmitte (flexible Spalten)


def _place_column(
    side: Side,
    pieces: list[_Piece],
    x: float,
    y: float,
    width: float,
    scale: float,
    opt: LayoutOptions,
) -> tuple[list[_Placed], float]:
    """Setzt die Ausschnitte einer Spalte untereinander.

    Die Höhen in `pieces` gelten für die Referenzbreite von `_stack`; `scale`
    ist das Verhältnis von `width` zu dieser Referenzbreite. Auch der Abstand
    zwischen den Ausschnitten wird mitskaliert, sodass die Spalte genau
    `total * scale` hoch ist.
    """
    placed: list[_Placed] = []
    for piece in pieces:
        ph = piece.height * scale
        placed.append(_Placed(side, piece, pymupdf.Rect(x, y, x + width, y + ph)))
        y += ph + opt.piece_gap_pt * scale
    return placed, y


def _fit(total: float, limit: float) -> float:
    """Maßstab (höchstens 1), mit dem eine Spalte der Höhe `total` in `limit` passt."""
    return 1.0 if total <= limit else limit / total


def _flex_widths(
    t_angabe: float, t_loesung: float, geo: _Geometry, opt: LayoutOptions
) -> tuple[float, float]:
    """Spaltenbreiten (Angabe, Lösung) für die flexible Anordnung.

    Eine Spalte der Breite w ist `t * w / col_w` hoch, wobei t ihre Höhe bei
    Standardbreite ist. Sie passt also auf eine Seite, solange
    w <= cap = col_w * usable_h / t. Beide Spalten teilen sich zusammen
    2 * col_w Breite (nutzbare Breite ohne die beiden Abstände zur Mittellinie).

    Ausgangspunkt ist, was jede Spalte allein bräuchte: min(cap, col_w). Bleibt
    dabei Breite übrig, weil die andere Spalte zu hoch ist und schrumpfen muss,
    darf die Spalte, die noch Luft nach oben hat, hineinwachsen - höchstens bis
    zu ihrer Seitenhöhe (cap) und bis `flex_max_ratio` * col_w.
    """
    col = geo.col_w
    limit = col * max(1.0, opt.flex_max_ratio)
    caps = [col * geo.usable_h / t for t in (t_angabe, t_loesung)]
    base = [min(c, col) for c in caps]
    free = 2 * col - sum(base)
    wa, wl = (min(c, b + free, limit) for c, b in zip(caps, base))
    return wa, wl


def _row_layout(pair: Pair, opt: LayoutOptions, geo: _Geometry) -> _Row | None:
    """Berechnet, wo die Ausschnitte einer Aufgabe innerhalb ihrer Zeile liegen.

    Nebeneinander: Angabe links, Lösung rechts, je in einer Spaltenbreite. Ist
        eine Spalte zu hoch für die Seite, wird nur sie verkleinert; die andere
        behält ihre Größe. Eine verkleinerte Spalte steht mittig in ihrer Hälfte.
    Flexibel nebeneinander: wie oben, aber freigewordene Breite geht an die
        andere Spalte (siehe _flex_widths); die Mittellinie wandert mit.
    Untereinander: Angabe oben, Lösung darunter, beide gleich breit über die
        ganze Seitenbreite; ist das zu hoch, wird beides gemeinsam so weit
        verkleinert, dass die Aufgabe auf eine Seite passt (zentriert).
    Zentriert (keine Lösung): nur die Angabe, mittig in Spaltenbreite.
        Ebenso eine Aufgabe mit nur einer Lösung (ohne Angabe), mit Scan-Filter.
    """
    only_loesung = bool(pair.loesung) and not pair.angabe
    if pair.centered or only_loesung:
        side = Side.LOESUNG if only_loesung else Side.ANGABE
        pieces, total = _stack(pair.clips(side), geo.col_w, opt)
        if total <= 0:
            return None
        s = _fit(total, geo.usable_h)
        x = (geo.w - geo.col_w * s) / 2
        placed, _ = _place_column(side, pieces, x, 0, geo.col_w * s, s, opt)
        return _Row(placed, total * s, two_columns=False)

    if pair.arrangement is Arrangement.STACKED:
        a_pieces, a_total = _stack(pair.angabe, geo.full_w, opt)
        l_pieces, l_total = _stack(pair.loesung, geo.full_w, opt)
        inner = opt.row_gap_pt if a_pieces and l_pieces else 0.0
        total = a_total + inner + l_total
        if total <= 0:
            return None
        s = _fit(total, geo.usable_h)
        width = geo.full_w * s
        x = (geo.w - width) / 2
        placed, y = _place_column(Side.ANGABE, a_pieces, x, 0, width, s, opt)
        divider = None
        if inner:
            y = a_total * s + inner * s
            divider = (x, x + width, a_total * s + inner * s / 2)
        more, _ = _place_column(Side.LOESUNG, l_pieces, x, y, width, s, opt)
        return _Row(placed + more, total * s, two_columns=False, divider=divider)

    stacks = {side: _stack(pair.clips(side), geo.col_w, opt) for side in Side}
    totals = {side: total for side, (_, total) in stacks.items()}
    if max(totals.values()) <= 0:
        return None

    flex = pair.arrangement is Arrangement.FLEX and all(t > 0 for t in totals.values())
    if flex:
        wa, wl = _flex_widths(totals[Side.ANGABE], totals[Side.LOESUNG], geo, opt)
        widths = {Side.ANGABE: wa, Side.LOESUNG: wl}
        free = 2 * geo.col_w - wa - wl
        x0 = geo.m + free / 2  # beide Spalten samt Mittellinie mittig auf der Seite
        xs = {Side.ANGABE: x0, Side.LOESUNG: x0 + wa + 2 * opt.gutter_pt}
        mid_x = x0 + wa + opt.gutter_pt
    else:
        widths = {side: geo.col_w * _fit(t, geo.usable_h) for side, t in totals.items()}
        halves = {Side.ANGABE: geo.m, Side.LOESUNG: geo.w / 2 + opt.gutter_pt}
        xs = {side: halves[side] + (geo.col_w - widths[side]) / 2 for side in Side}
        mid_x = geo.w / 2

    placed = []
    height = 0.0
    for side, (pieces, total) in stacks.items():
        s = widths[side] / geo.col_w
        p, _ = _place_column(side, pieces, xs[side], 0, widths[side], s, opt)
        placed += p
        height = max(height, total * s)
    return _Row(
        placed,
        height,
        two_columns=True,
        mid_x=None if abs(mid_x - geo.w / 2) < 1e-6 else mid_x,
    )


# Eine andere Anordnung gilt als Vorschlag, wenn dadurch eine Seite mindestens so
# viel größer wird, ohne dass die andere merklich kleiner wird.
SUGGEST_MIN_GAIN = 1.3
SUGGEST_MAX_LOSS = 0.8


def arrangement_gains(
    pair: Pair, opt: LayoutOptions
) -> dict[Arrangement, dict[Side, float]]:
    """Wie groß Angabe und Lösung in den anderen Anordnungen wären.

    Verglichen wird die Breite, in der eine Seite gesetzt wird, mit der
    aktuellen Anordnung der Aufgabe: 1.6 heißt 1,6-mal so groß. Es kommen nur
    Seiten vor, die Ausschnitte haben. Leer, wenn es nichts zu vergleichen gibt
    (leere Aufgabe, ohne Lösung bzw. ohne Angabe: dort ist die Anordnung egal).
    """
    if pair.centered or not pair.angabe or not pair.loesung:
        return {}
    geo = _Geometry.of(opt)

    def widths(arrangement: Arrangement) -> dict[Side, float] | None:
        row = _row_layout(replace(pair, arrangement=arrangement), opt, geo)
        if row is None:
            return None
        return {
            side: next(p.rect.width for p in row.placed if p.side is side)
            for side in Side
            if pair.clips(side)
        }

    current = widths(pair.arrangement)
    if current is None:
        return {}
    result: dict[Arrangement, dict[Side, float]] = {}
    for arrangement in Arrangement:
        if arrangement is pair.arrangement:
            continue
        other = widths(arrangement)
        if other is not None:
            result[arrangement] = {s: other[s] / current[s] for s in current}
    return result


def is_suggestion(factors: dict[Side, float]) -> bool:
    """Ob eine Anordnung mit diesen Größenfaktoren einen Hinweis wert ist."""
    return (
        max(factors.values()) >= SUGGEST_MIN_GAIN
        and min(factors.values()) >= SUGGEST_MAX_LOSS
    )


def _draw_piece(
    page: pymupdf.Page,
    target: pymupdf.Rect,
    doc: pymupdf.Document,
    piece: _Piece,
    side: Side,
    opt: LayoutOptions,
    cache: FilterCache | None,
) -> None:
    rot = 90 if piece.rotated else 0
    src_w = piece.clip.rect.height if piece.rotated else piece.clip.rect.width
    out_scale = target.width / src_w
    use_filter = (
        HAVE_CV
        and opt.scan_filter is not ScanFilter.OFF
        and side is Side.LOESUNG
        and not piece.clip.no_scan
    )
    try:
        if is_raster_clip(doc, piece.clip):
            if use_filter:
                img = filtered_clip_png(doc, piece.clip, opt, out_scale, cache)
            else:
                img = raster_clip_jpeg(doc, piece.clip, opt, out_scale, cache)
            page.insert_image(target, stream=img, rotate=rot)
        else:
            page.show_pdf_page(
                target, doc, piece.clip.page, clip=piece.clip.rect, rotate=rot
            )
    except ValueError:
        pass  # z. B. völlig leere Quellseite: nichts zu zeigen


def build_output(
    doc_angabe: pymupdf.Document | None,
    doc_loesung: pymupdf.Document | None,
    pairs: list[Pair],
    opt: LayoutOptions,
    cache: FilterCache | None = None,
    regions: list[tuple[int, int, pymupdf.Rect]] | None = None,
) -> pymupdf.Document:
    """Setzt alle Aufgaben in ein A4-Querformat-PDF.

    Jede Aufgabe ist eine Zeile (Anordnung siehe _row_layout). Die nächste
    Aufgabe beginnt darunter. Passt eine Aufgabe nicht mehr auf die Seite,
    beginnt sie auf einer neuen Seite. Ist sie höher als eine ganze Seite,
    wird sie verkleinert. Die Mittellinie läuft nur durch zweispaltige Zeilen.

    Args:
        doc_angabe: Quelldokument der Angabe.
        doc_loesung: Quelldokument der Lösung.
        pairs: Die Aufgaben in Reihenfolge.
        opt: Layout-Einstellungen.
        cache: Optionaler Cache für gefilterte Bilder (beschleunigt die Vorschau).
        regions: Wird, falls angegeben, gefüllt mit (Index der Aufgabe, Seitenindex,
            belegter Bereich) je gesetzter Aufgabe, z. B. zum Hervorheben.

    Returns:
        Das neue Dokument (leer, wenn es keine Ausschnitte gibt).
    """
    out = pymupdf.open()
    geo = _Geometry.of(opt)
    w, h, m = geo.w, geo.h, geo.m
    docs = {Side.ANGABE: doc_angabe, Side.LOESUNG: doc_loesung}

    page: pymupdf.Page | None = None
    y = m
    seg_start: float | None = None  # offener Abschnitt der Mittellinie

    def close_mid_line(end_y: float) -> None:
        nonlocal seg_start
        if (
            opt.mid_line
            and page is not None
            and seg_start is not None
            and end_y > seg_start
        ):
            page.draw_line(
                (w / 2, seg_start),
                (w / 2, end_y),
                color=opt.line_color,
                width=opt.line_width,
            )
        seg_start = None

    for index, pair in enumerate(pairs):
        row = _row_layout(pair, opt, geo)
        if row is None:
            continue

        if page is None or (y > m and y + row.height > h - m):
            close_mid_line(h - m)
            page = out.new_page(width=w, height=h)
            y = m
            band_top = m
        else:
            band_top = y - opt.row_gap_pt / 2
            if opt.separator_line:
                page.draw_line(
                    (m, band_top),
                    (w - m, band_top),
                    color=opt.line_color,
                    width=opt.line_width * 0.8,
                )
        if not row.two_columns or row.mid_x is not None:
            close_mid_line(band_top)
        elif seg_start is None:
            seg_start = band_top
        if row.mid_x is not None and opt.mid_line:  # flexible Zeile: eigene Mittellinie
            page.draw_line(
                (row.mid_x, band_top),
                (row.mid_x, min(y + row.height + opt.row_gap_pt / 2, h - m)),
                color=opt.line_color,
                width=opt.line_width,
            )

        if regions is not None:
            regions.append(
                (index, out.page_count - 1, pymupdf.Rect(m, y, w - m, y + row.height))
            )
        for pl in row.placed:
            doc = docs[pl.side]
            if doc is not None:
                target = pymupdf.Rect(
                    pl.rect.x0, y + pl.rect.y0, pl.rect.x1, y + pl.rect.y1
                )
                _draw_piece(page, target, doc, pl.piece, pl.side, opt, cache)
        if row.divider is not None and opt.separator_line:
            x0, x1, dy = row.divider
            page.draw_line(
                (x0, y + dy),
                (x1, y + dy),
                color=opt.line_color,
                width=opt.line_width * 0.6,
                dashes="[3 3] 0",
            )

        y += row.height + opt.row_gap_pt

    close_mid_line(h - m)
    return out
