"""Tests für den automatischen Zuschnitt von Weißraum."""

from __future__ import annotations

import pymupdf
import pytest

from uebung_merger.model import Clip, Pair, Side
from uebung_merger.trim import PAD_PT, content_rect, trim_clip, trim_pairs


def make_doc(draw) -> pymupdf.Document:
    doc = pymupdf.open()
    page = doc.new_page(width=600, height=800)
    draw(page)
    return doc


def ink_block(page: pymupdf.Page) -> None:
    page.draw_rect(pymupdf.Rect(200, 300, 400, 340), color=(0, 0, 0), fill=(0, 0, 0))


BLOCK = pymupdf.Rect(200, 300, 400, 340)


def test_trims_whitespace_around_content():
    doc = make_doc(ink_block)
    r = content_rect(doc, 0, pymupdf.Rect(50, 100, 550, 700))
    assert r.contains(BLOCK)  # nichts vom Inhalt abgeschnitten
    assert r.width < 220 and r.height < 60  # aber der Rand ist weg
    assert r.x0 == pytest.approx(BLOCK.x0 - PAD_PT, abs=2)
    assert r.y1 == pytest.approx(BLOCK.y1 + PAD_PT, abs=2)


def test_blank_clip_is_unchanged():
    doc = make_doc(lambda p: None)
    rect = pymupdf.Rect(50, 100, 550, 700)
    assert content_rect(doc, 0, rect) == rect


def test_tight_clip_stays_inside_original():
    doc = make_doc(ink_block)
    rect = pymupdf.Rect(200, 300, 400, 340)
    r = content_rect(doc, 0, rect)
    assert rect.contains(r)
    assert r.width == pytest.approx(rect.width, abs=3)


def test_light_gridlines_and_dust_are_ignored():
    def draw(page: pymupdf.Page) -> None:
        for y in range(0, 800, 20):
            page.draw_line((0, y), (600, y), color=(0.8, 0.8, 0.8), width=0.5)
        ink_block(page)
        page.draw_circle((60, 120), 0.2, color=(0, 0, 0), fill=(0, 0, 0), width=0.1)  # Staub

    r = content_rect(make_doc(draw), 0, pymupdf.Rect(50, 100, 550, 700))
    assert r.contains(BLOCK)
    assert r.height < 80


def test_light_on_dark_background():
    def draw(page: pymupdf.Page) -> None:
        page.draw_rect(page.rect, fill=(0, 0, 0))
        page.draw_rect(BLOCK, fill=(1, 1, 1))

    r = content_rect(make_doc(draw), 0, pymupdf.Rect(50, 100, 550, 700))
    assert r.contains(BLOCK)
    assert r.width < 220


def test_tiny_content_keeps_minimum_size():
    def draw(page: pymupdf.Page) -> None:
        page.draw_rect(pymupdf.Rect(300, 400, 304, 404), fill=(0, 0, 0))

    r = content_rect(make_doc(draw), 0, pymupdf.Rect(50, 100, 550, 700))
    assert r.width >= 11 and r.height >= 11


def test_trim_pairs_trims_both_sides_and_keeps_flags():
    angabe, loesung = make_doc(ink_block), make_doc(ink_block)
    big = pymupdf.Rect(50, 100, 550, 700)
    pair = Pair([Clip(0, big, rotate=True)], [Clip(0, big, no_scan=True)])
    cache: dict = {}
    (out,) = trim_pairs([pair], {Side.ANGABE: angabe, Side.LOESUNG: loesung}, cache)
    assert out.angabe[0].rect.height < 100 and out.loesung[0].rect.height < 100
    assert out.angabe[0].rotate and out.loesung[0].no_scan
    assert pair.angabe[0].rect == big  # Original unverändert
    assert len(cache) == 2
    assert trim_clip(angabe, pair.angabe[0], cache).rect == out.angabe[0].rect


def test_trim_pairs_without_document_leaves_side_alone():
    angabe = make_doc(ink_block)
    clip = Clip(0, pymupdf.Rect(50, 100, 550, 700))
    (out,) = trim_pairs(
        [Pair([clip], [clip])], {Side.ANGABE: angabe, Side.LOESUNG: None}
    )
    assert out.loesung[0].rect == clip.rect
    assert out.angabe[0].rect != clip.rect
