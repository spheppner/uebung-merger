"""Tests für die Seitenaufteilung (Maße, Skalierung, flexible Spalten)."""

from __future__ import annotations

import pymupdf
import pytest

from uebung_merger.layout import (
    _Geometry,
    _flex_widths,
    _row_layout,
    arrangement_gains,
    build_output,
    is_suggestion,
)
from uebung_merger.model import Arrangement, Clip, Pair, Side
from uebung_merger.options import LayoutOptions

OPT = LayoutOptions()
GEO = _Geometry.of(OPT)


def clip(width: float, height: float, page: int = 0) -> Clip:
    return Clip(page, pymupdf.Rect(0, 0, width, height))


def pair(angabe_h: float, loesung_h: float, arrangement=Arrangement.SIDE, n=1) -> Pair:
    """Je n Ausschnitte der gleichen Breite 400; Höhe der Ausschnitte wie angegeben."""
    return Pair(
        [clip(400, angabe_h) for _ in range(n)],
        [clip(400, loesung_h) for _ in range(n)],
        arrangement=arrangement,
    )


def widths(row) -> dict[Side, float]:
    return {s: next(p.rect.width for p in row.placed if p.side is s) for s in Side}


def column_height(row, side: Side) -> float:
    ps = [p.rect for p in row.placed if p.side is side]
    return max(r.y1 for r in ps) - min(r.y0 for r in ps)


def test_geometry_two_columns_fill_page():
    assert 2 * GEO.col_w + 2 * OPT.gutter_pt == pytest.approx(GEO.full_w)


def test_side_columns_scale_independently():
    # Lösung sehr hoch (muss schrumpfen), Angabe niedrig (soll nicht mitschrumpfen)
    row = _row_layout(pair(100, 2000), OPT, GEO)
    w = widths(row)
    assert w[Side.ANGABE] == pytest.approx(GEO.col_w)
    assert w[Side.LOESUNG] < GEO.col_w
    assert column_height(row, Side.LOESUNG) == pytest.approx(GEO.usable_h)
    assert row.height == pytest.approx(GEO.usable_h)


def test_side_shrunk_column_is_centered_in_its_half():
    row = _row_layout(pair(100, 2000), OPT, GEO)
    r = next(p.rect for p in row.placed if p.side is Side.LOESUNG)
    half_x0 = GEO.w / 2 + OPT.gutter_pt
    assert (r.x0 - half_x0) == pytest.approx((half_x0 + GEO.col_w) - r.x1)


def test_side_normal_case_unchanged():
    row = _row_layout(pair(100, 150), OPT, GEO)
    assert widths(row) == pytest.approx({Side.ANGABE: GEO.col_w, Side.LOESUNG: GEO.col_w})
    assert row.mid_x is None


def test_flex_equals_side_when_everything_fits():
    side = _row_layout(pair(100, 150), OPT, GEO)
    flex = _row_layout(pair(100, 150, Arrangement.FLEX), OPT, GEO)
    assert widths(flex) == pytest.approx(widths(side))
    assert flex.mid_x is None  # Mittellinie bleibt in der Seitenmitte


def test_flex_gives_freed_width_to_other_column():
    side = _row_layout(pair(100, 2000), OPT, GEO)
    flex = _row_layout(pair(100, 2000, Arrangement.FLEX), OPT, GEO)
    ws, wf = widths(side), widths(flex)
    assert wf[Side.LOESUNG] == pytest.approx(ws[Side.LOESUNG])
    assert wf[Side.ANGABE] > ws[Side.ANGABE]
    # nie mehr als die Seite hergibt und nie über flex_max_ratio
    assert wf[Side.ANGABE] + wf[Side.LOESUNG] <= 2 * GEO.col_w + 1e-6
    assert wf[Side.ANGABE] <= OPT.flex_max_ratio * GEO.col_w + 1e-6
    # beide Spalten passen auf die Seite
    assert column_height(flex, Side.ANGABE) <= GEO.usable_h + 1e-6
    assert column_height(flex, Side.LOESUNG) <= GEO.usable_h + 1e-6


def test_flex_columns_stay_inside_margins_and_dont_overlap():
    for angabe_h, loesung_h in [(100, 2000), (2000, 100), (3000, 3000), (50, 5000)]:
        row = _row_layout(pair(angabe_h, loesung_h, Arrangement.FLEX), OPT, GEO)
        a = next(p.rect for p in row.placed if p.side is Side.ANGABE)
        l = next(p.rect for p in row.placed if p.side is Side.LOESUNG)
        assert a.x0 >= GEO.m - 1e-6 and l.x1 <= GEO.w - GEO.m + 1e-6
        mid = row.mid_x if row.mid_x is not None else GEO.w / 2
        assert a.x1 + OPT.gutter_pt == pytest.approx(mid)
        assert l.x0 - OPT.gutter_pt == pytest.approx(mid)


def test_flex_growth_is_capped_by_page_height():
    # Angabe so hoch, dass sie bei 1,2-facher Breite genau die Seite füllt
    t = GEO.usable_h / 1.2
    angabe_h = (t - 0) * 400 / GEO.col_w  # Höhe bei Standardbreite == t
    row = _row_layout(pair(angabe_h, 3000, Arrangement.FLEX), OPT, GEO)
    assert widths(row)[Side.ANGABE] == pytest.approx(1.2 * GEO.col_w)
    assert column_height(row, Side.ANGABE) == pytest.approx(GEO.usable_h)


def test_flex_with_empty_side_falls_back_to_side():
    p = Pair([clip(400, 100)], [], arrangement=Arrangement.FLEX)
    row = _row_layout(p, OPT, GEO)
    (placed,) = row.placed
    assert placed.rect.width == pytest.approx(GEO.col_w)


def test_flex_widths_formula_directly():
    col = GEO.col_w
    # beide passen: Standardbreite
    assert _flex_widths(100, 100, GEO, OPT) == pytest.approx((col, col))
    # beide zu hoch: jede schrumpft auf ihr eigenes Maß, kein Wachstum
    ta, tl = GEO.usable_h * 2, GEO.usable_h * 4
    wa, wl = _flex_widths(ta, tl, GEO, OPT)
    assert (wa, wl) == pytest.approx((col / 2, col / 4))


def test_stacked_shrinks_both_together_to_fit_page():
    row = _row_layout(pair(1500, 1500, Arrangement.STACKED), OPT, GEO)
    w = widths(row)
    assert w[Side.ANGABE] == pytest.approx(w[Side.LOESUNG])
    assert row.height == pytest.approx(GEO.usable_h)


def test_gains_relative_to_current_arrangement():
    p = pair(100, 2000)
    gains = arrangement_gains(p, OPT)
    assert Arrangement.SIDE not in gains
    flex = gains[Arrangement.FLEX]
    assert flex[Side.LOESUNG] == pytest.approx(1.0)
    assert flex[Side.ANGABE] > 1.3
    assert is_suggestion(flex)
    # vom flexiblen Modus aus gesehen ist "nebeneinander" kleiner, aber kein Vorschlag
    back = arrangement_gains(
        Pair(p.angabe, p.loesung, arrangement=Arrangement.FLEX), OPT
    )[Arrangement.SIDE]
    assert back[Side.ANGABE] == pytest.approx(1 / flex[Side.ANGABE])
    assert not is_suggestion(back)


def test_gains_empty_without_both_sides():
    assert arrangement_gains(Pair([clip(10, 10)], []), OPT) == {}
    assert arrangement_gains(Pair([clip(10, 10)], [clip(10, 10)], centered=True), OPT) == {}


def test_build_output_flex_draws_on_page():
    src = pymupdf.open()
    src.new_page(width=400, height=3000)
    out = build_output(src, src, [pair(100, 2000, Arrangement.FLEX)], OPT)
    assert out.page_count == 1
    out_side = build_output(src, src, [pair(100, 2000)], OPT)
    assert out_side.page_count == 1
