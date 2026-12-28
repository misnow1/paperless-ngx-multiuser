"""Blank-page removal never loses a real page. The PDFs are made for each run."""

from collections.abc import Callable
from pathlib import Path

import pikepdf
import pytest
from pikepdf import Array, Dictionary, Name

from tests.conftest import Paperless
from tests.test_pre_consume import BLANK, INKED, make_pdf, page_widths

# The page under test is the middle one, between two pages with a lot of ink.
WIDTHS = [500, 510, 520]
WITHOUT_MIDDLE = [500, 520]


def three_pages(middle: tuple[int, int] | None = BLANK) -> pikepdf.Pdf:
    return make_pdf([(500, INKED), (510, middle), (520, INKED)])


def wrong_contents(pdf: pikepdf.Pdf) -> None:
    pdf.pages[1].obj.Contents = Name.Wrong


def zero_size(pdf: pikepdf.Pdf) -> None:
    pdf.pages[1].obj.MediaBox = Array([0, 0, 0, 0])


def broken_image(pdf: pikepdf.Pdf) -> None:
    image = pikepdf.Stream(
        pdf,
        b"\xff\xd8junk",
        Type=Name.XObject,
        Subtype=Name.Image,
        Width=100,
        Height=100,
        ColorSpace=Name.DeviceRGB,
        BitsPerComponent=8,
        Filter=Name.DCTDecode,
    )
    page = pdf.pages[1].obj
    page.Resources = Dictionary(XObject=Dictionary(Im0=pdf.make_indirect(image)))
    page.Contents = pdf.make_stream(b"q 400 0 0 600 50 50 cm /Im0 Do Q")


def add_text(pdf: pikepdf.Pdf, mode: int) -> None:
    """Write one short line, which has little ink. Mode 3 is invisible text, as OCR writes it."""
    font = Dictionary(Type=Name.Font, Subtype=Name.Type1, BaseFont=Name.Helvetica)
    page = pdf.pages[1].obj
    page.Resources = Dictionary(Font=Dictionary(F1=pdf.make_indirect(font)))
    page.Contents = pdf.make_stream(
        f"BT {mode} Tr /F1 11 Tf 72 600 Td (Total due 12.00) Tj ET".encode()
    )


def add_annotation(pdf: pikepdf.Pdf, subtype: str) -> None:
    note = Dictionary(Type=Name.Annot, Subtype=Name(subtype), Rect=Array([50, 50, 70, 70]))
    pdf.pages[1].obj.Annots = Array([pdf.make_indirect(note)])


def save_with_duplicate_key(pdf: pikepdf.Pdf, document: Path) -> None:
    """Save a PDF that qpdf reads with a warning, and Ghostscript without a notice."""
    pdf.save(document, object_stream_mode=pikepdf.ObjectStreamMode.disable)
    content = document.read_bytes()
    document.write_bytes(content.replace(b"trailer <<", b"trailer << /Foo 1 /Foo 2", 1))


@pytest.mark.parametrize("damage", [wrong_contents, zero_size, broken_image])
def test_a_page_that_cannot_be_measured_is_kept(
    paperless: Paperless, tmp_path: Path, damage: Callable[[pikepdf.Pdf], None]
) -> None:
    document = tmp_path / "damaged-page.pdf"
    pdf = three_pages()
    damage(pdf)
    pdf.save(document)

    result = paperless.pre_consume(document)

    assert result.returncode == 0, result.stderr.decode()
    # The width of the zero-size page is 0, so count the pages.
    assert len(page_widths(document)) == 3
    assert b"Page 2 cannot be measured: page kept" in result.stderr


def test_a_damaged_file_keeps_its_blank_page(paperless: Paperless, tmp_path: Path) -> None:
    document = tmp_path / "damaged-file.pdf"
    three_pages().save(document)
    content = document.read_bytes()
    start = content.rindex(b"startxref\n")
    document.write_bytes(content[:start] + b"startxref\n7\n%%EOF\n")

    result = paperless.pre_consume(document)

    assert result.returncode == 0, result.stderr.decode()
    assert page_widths(document) == WIDTHS


def test_the_threshold_is_half_of_the_ink_unit(paperless: Paperless, tmp_path: Path) -> None:
    document = tmp_path / "threshold.pdf"
    # The marks have about 0.8 and 0.4 ink.
    make_pdf([(500, (40, 70)), (500, (35, 40)), (520, INKED)]).save(document)

    result = paperless.pre_consume(document)

    assert result.returncode == 0, result.stderr.decode()
    assert page_widths(document) == [500, 520]


@pytest.mark.parametrize("mode", [0, 3])
def test_a_page_with_little_ink_and_some_text_is_kept(
    paperless: Paperless, tmp_path: Path, mode: int
) -> None:
    document = tmp_path / "text.pdf"
    pdf = three_pages()
    add_text(pdf, mode)
    pdf.save(document)

    result = paperless.pre_consume(document)

    assert result.returncode == 0, result.stderr.decode()
    assert page_widths(document) == WIDTHS


@pytest.mark.parametrize(
    ("subtype", "expected"), [("/Text", WIDTHS), ("/FreeText", WIDTHS), ("/Link", WITHOUT_MIDDLE)]
)
def test_only_a_link_does_not_keep_a_blank_page(
    paperless: Paperless, tmp_path: Path, subtype: str, expected: list[int]
) -> None:
    document = tmp_path / "annotated.pdf"
    pdf = three_pages()
    add_annotation(pdf, subtype)
    pdf.save(document)

    result = paperless.pre_consume(document)

    assert result.returncode == 0, result.stderr.decode()
    assert page_widths(document) == expected


def test_a_title_that_looks_like_a_page_count_has_no_effect(
    paperless: Paperless, tmp_path: Path
) -> None:
    document = tmp_path / "titled.pdf"
    pdf = make_pdf([(500, BLANK), (510, INKED)])
    pdf.docinfo["/Title"] = "3 Pages: x"
    pdf.save(document)

    result = paperless.pre_consume(document)

    assert result.returncode == 0, result.stderr.decode()
    assert page_widths(document) == [510]


def test_a_pdf_with_no_blank_page_is_unchanged(paperless: Paperless, tmp_path: Path) -> None:
    document = tmp_path / "full.pdf"
    make_pdf([(500, INKED), (520, INKED)]).save(document)
    before = document.read_bytes()

    result = paperless.pre_consume(document)

    assert result.returncode == 0, result.stderr.decode()
    assert document.read_bytes() == before


def test_a_qpdf_warning_does_not_fail_the_import(paperless: Paperless, tmp_path: Path) -> None:
    document = tmp_path / "warning.pdf"
    save_with_duplicate_key(three_pages(), document)

    result = paperless.pre_consume(document)

    assert result.returncode == 0, result.stderr.decode()
    assert page_widths(document) == WITHOUT_MIDDLE
    assert b"qpdf reported warnings" in result.stderr


def test_a_qpdf_error_fails_the_import(paperless: Paperless, tmp_path: Path) -> None:
    document = tmp_path / "error.pdf"
    save_with_duplicate_key(three_pages(), document)
    before = document.read_bytes()
    # qpdf cannot rename the input over a directory.
    (tmp_path / "error.pdf.~qpdf-orig").mkdir()

    result = paperless.pre_consume(document)

    assert result.returncode != 0
    assert document.read_bytes() == before
