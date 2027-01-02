"""Blank-page removal never loses a real page. The PDFs are made for each run."""

import re
import subprocess
from collections.abc import Callable
from pathlib import Path

import pikepdf
import pytest
from pikepdf import Array, Dictionary, Name

from tests.conftest import IMAGE_PYTHON, Paperless
from tests.test_pre_consume import BLANK, INKED, make_pdf, page_widths

# The page under test is the middle one, between two pages with a lot of ink.
WIDTHS = [500, 510, 520]
WITHOUT_MIDDLE = [500, 520]
# Page 2 as the JPEG that a scanner makes. A 510x700 pt page is 2125x2917 pixels at 300 dpi.
RENDER_PAGE_2 = [
    *("gs", "-q", "-o", "-"),
    *("-dFirstPage=2", "-dLastPage=2"),
    *("-sDEVICE=jpeggray", "-r300"),
]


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


def stand_in(tmp_path: Path, tool: str, body: str) -> Path:
    """Make a folder with a shell program that replaces `tool` of the image."""
    tools = tmp_path / "tools"
    tools.mkdir()
    (tools / tool).write_text(f"#!/bin/sh\n{body}")
    (tools / tool).chmod(0o755)
    return tools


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
    assert list(tmp_path.iterdir()) == [document]


def test_a_qpdf_error_fails_the_import(paperless: Paperless, tmp_path: Path) -> None:
    document = tmp_path / "error.pdf"
    save_with_duplicate_key(three_pages(), document)
    before = document.read_bytes()
    # The stand-in counts the pages, then writes part of the new file and fails.
    tools = stand_in(
        tmp_path,
        "qpdf",
        '[ "$1" = --show-npages ] && exec /usr/bin/qpdf "$@"\n'
        'for out; do :; done\necho partial >"$out"\nexit 2\n',
    )

    result = paperless.pre_consume(document, tools=tools)

    assert result.returncode != 0
    assert document.read_bytes() == before
    assert set(tmp_path.iterdir()) == {document, tools}


def test_a_scanned_line_of_text_is_kept(paperless: Paperless, tmp_path: Path) -> None:
    """A scan is an image with no text layer, so only OCR can find its text."""
    typed = tmp_path / "typed.pdf"
    pdf = three_pages()
    add_text(pdf, 0)
    pdf.save(typed)
    image = pikepdf.Stream(
        pdf,
        subprocess.run(
            [*RENDER_PAGE_2, str(typed)],
            check=True,
            capture_output=True,
        ).stdout,
        Type=Name.XObject,
        Subtype=Name.Image,
        Width=2125,
        Height=2917,
        ColorSpace=Name.DeviceGray,
        BitsPerComponent=8,
        Filter=Name.DCTDecode,
    )
    page = pdf.pages[1].obj
    page.Resources = Dictionary(XObject=Dictionary(Im0=pdf.make_indirect(image)))
    page.Contents = pdf.make_stream(b"q 510 0 0 700 0 0 cm /Im0 Do Q")
    document = tmp_path / "scanned.pdf"
    pdf.save(document)

    result = paperless.pre_consume(document)

    assert result.returncode == 0, result.stderr.decode()
    assert page_widths(document) == WIDTHS
    assert b"and OCR text: page kept" in result.stderr


def test_a_cropped_page_is_measured_on_its_visible_area(
    paperless: Paperless, tmp_path: Path
) -> None:
    document = tmp_path / "cropped.pdf"
    pdf = three_pages()
    page = pdf.pages[1].obj
    # A mark of about 0.33 ink on the full page, and about 30 on the visible area.
    page.MediaBox = Array([0, 0, 2000, 3000])
    page.CropBox = Array([0, 0, 200, 300])
    page.Contents = pdf.make_stream(b"0 g 10 10 100 200 re f")
    pdf.save(document)

    result = paperless.pre_consume(document)

    assert result.returncode == 0, result.stderr.decode()
    assert len(page_widths(document)) == 3
    # Only the ink keeps the page. An OCR line or a failed measurement would also leave three pages.
    assert re.search(rb"Page 2 has ink [0-9.]+: page kept", result.stderr), result.stderr


def test_an_unmeasurable_page_stops_each_removal(paperless: Paperless, tmp_path: Path) -> None:
    document = tmp_path / "mixed.pdf"
    pdf = make_pdf([(500, INKED), (510, BLANK), (520, INKED)])
    pdf.pages[2].obj.Contents = Name.Wrong
    pdf.save(document)
    before = document.read_bytes()

    result = paperless.pre_consume(document)

    assert result.returncode == 0, result.stderr.decode()
    assert document.read_bytes() == before
    assert b"No page removed" in result.stderr


@pytest.mark.parametrize(
    ("tool", "check"),
    [("pdftotext", "text"), ("tesseract", "OCR"), ("python3", "annotation")],
)
def test_a_failed_check_keeps_the_page_and_says_so(
    paperless: Paperless, tmp_path: Path, tool: str, check: str
) -> None:
    # removepassword.py also runs python3, so that stand-in fails only the check, which uses -I.
    python3 = f'[ "$1" = -I ] || exec {IMAGE_PYTHON} "$@"\n' if tool == "python3" else ""
    tools = stand_in(tmp_path, tool, f"{python3}exit 1\n")
    document = tmp_path / "unchecked.pdf"
    three_pages().save(document)

    result = paperless.pre_consume(document, tools=tools)

    assert result.returncode == 0, result.stderr.decode()
    assert page_widths(document) == WIDTHS
    assert f"Page 2: the {check} check failed: page kept".encode() in result.stderr


def test_the_log_names_the_removed_pages(paperless: Paperless, tmp_path: Path) -> None:
    document = tmp_path / "logged.pdf"
    three_pages().save(document)

    result = paperless.pre_consume(document)

    assert result.returncode == 0, result.stderr.decode()
    assert b"Removed pages: 2" in result.stderr


def test_the_log_of_an_all_blank_pdf_reports_no_removal(
    paperless: Paperless, tmp_path: Path
) -> None:
    document = tmp_path / "all-blank.pdf"
    make_pdf([(500, BLANK), (510, BLANK)]).save(document)

    result = paperless.pre_consume(document)

    assert result.returncode == 0, result.stderr.decode()
    assert b"Each page is blank: no page removed" in result.stderr
    assert b"Removed pages" not in result.stderr


def test_a_name_that_is_not_ascii_has_no_effect(paperless: Paperless, tmp_path: Path) -> None:
    document = tmp_path / "Müller Überweisung.pdf"
    three_pages().save(document)

    result = paperless.pre_consume(document)

    assert result.returncode == 0, result.stderr.decode(errors="replace")
    assert page_widths(document) == WITHOUT_MIDDLE


@pytest.mark.parametrize(
    ("value", "warns"), [(None, False), ("false", False), ("TRUE", True), ("1", True)]
)
def test_only_true_removes_a_page(
    paperless: Paperless, tmp_path: Path, value: str | None, warns: bool
) -> None:
    document = tmp_path / "log-only.pdf"
    three_pages().save(document)
    before = document.read_bytes()

    result = paperless.pre_consume(document, remove=value)

    assert result.returncode == 0, result.stderr.decode()
    assert document.read_bytes() == before
    assert b"Would remove pages: 2" in result.stderr
    assert b"Removed pages" not in result.stderr
    assert (b"is not true or false" in result.stderr) is warns


# Each name has 255 bytes, the limit of the file system. `ü` has two bytes.
@pytest.mark.parametrize("name", ["a" * 251 + ".pdf", "ü" * 125 + "a.pdf"], ids=["ascii", "utf-8"])
def test_a_long_name_has_no_effect(paperless: Paperless, tmp_path: Path, name: str) -> None:
    document = tmp_path / name
    three_pages().save(document)

    result = paperless.pre_consume(document)

    assert result.returncode == 0, result.stderr.decode(errors="replace")
    assert page_widths(document) == WITHOUT_MIDDLE
    assert list(tmp_path.iterdir()) == [document]


def test_a_file_that_cannot_be_replaced_fails_the_import(
    paperless: Paperless, tmp_path: Path
) -> None:
    document = tmp_path / "kept.pdf"
    three_pages().save(document)
    before = document.read_bytes()
    tools = stand_in(tmp_path, "mv", "exit 1\n")

    result = paperless.pre_consume(document, tools=tools)

    assert result.returncode != 0
    assert document.read_bytes() == before
    assert b"Removed pages" not in result.stderr
    assert set(tmp_path.iterdir()) == {document, tools}
