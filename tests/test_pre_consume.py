"""The basic behaviour of the pre-consume scripts. The PDFs and passwords are made for each run."""

import secrets
from pathlib import Path

import pikepdf

from tests.conftest import Paperless

# The mark on a page is the size of a black rectangle. The comment gives the ink that Ghostscript
# measures. The script removes a page at or below its threshold.
INKED = (400, 600)  # about 50
FAINT = (70, 100)  # about 2
SPECK = (20, 26)  # about 0.15, as much as a scanned blank page
BLANK = None


def make_pdf(pages: list[tuple[int, tuple[int, int] | None]]) -> pikepdf.Pdf:
    """Return a new PDF with one page for each (width, mark). The width tells the pages apart."""
    pdf = pikepdf.new()
    for width, mark in pages:
        page = pdf.add_blank_page(page_size=(width, 700))
        if mark:
            page.obj.Contents = pdf.make_stream(f"0 g 50 50 {mark[0]} {mark[1]} re f".encode())
    return pdf


def page_widths(path: Path) -> list[int]:
    with pikepdf.open(path) as pdf:
        return [int(page.mediabox[2]) for page in pdf.pages]


def test_blank_page_is_removed(paperless: Paperless, tmp_path: Path) -> None:
    document = tmp_path / "scan.pdf"
    make_pdf([(500, INKED), (510, BLANK), (520, INKED)]).save(document)

    result = paperless.pre_consume(document)

    assert result.returncode == 0, result.stderr.decode()
    assert page_widths(document) == [500, 520]


def test_faint_page_is_kept_and_speck_is_removed(paperless: Paperless, tmp_path: Path) -> None:
    document = tmp_path / "faint.pdf"
    make_pdf([(500, FAINT), (510, SPECK), (520, INKED)]).save(document)

    result = paperless.pre_consume(document)

    assert result.returncode == 0, result.stderr.decode()
    assert page_widths(document) == [500, 520]


def test_all_blank_pdf_is_unchanged(paperless: Paperless, tmp_path: Path) -> None:
    document = tmp_path / "blank.pdf"
    make_pdf([(500, BLANK), (510, BLANK)]).save(document)
    before = document.read_bytes()

    result = paperless.pre_consume(document)

    assert result.returncode == 0, result.stderr.decode()
    assert document.read_bytes() == before


def test_non_pdf_is_skipped(paperless: Paperless, tmp_path: Path) -> None:
    document = tmp_path / "notes.txt"
    document.write_bytes(b"not a PDF\n")

    result = paperless.pre_consume(document)

    assert result.returncode == 0, result.stderr.decode()
    assert document.read_bytes() == b"not a PDF\n"


def test_encrypted_pdf_is_unlocked(paperless: Paperless, tmp_path: Path) -> None:
    document = tmp_path / "locked.pdf"
    password = secrets.token_hex(16)
    paperless.set_passwords(secrets.token_hex(16), password)
    encryption = pikepdf.Encryption(owner=secrets.token_hex(16), user=password)
    make_pdf([(500, INKED), (520, INKED)]).save(document, encryption=encryption)

    result = paperless.pre_consume(document)

    assert result.returncode == 0, result.stderr.decode()
    with pikepdf.open(document) as pdf:
        assert not pdf.is_encrypted
        contents = [page.obj.Contents.read_bytes() for page in pdf.pages]
    assert contents == [b"0 g 50 50 400 600 re f"] * 2


def test_only_a_pdf_attachment_is_extracted(paperless: Paperless, tmp_path: Path) -> None:
    attachment = tmp_path / "attachment.pdf"
    make_pdf([(400, INKED)]).save(attachment)
    name = f"{secrets.token_hex(8)}.pdf"
    document = tmp_path / "carrier.pdf"
    pdf = make_pdf([(500, INKED)])
    pdf.attachments[name] = pikepdf.AttachedFileSpec(pdf, attachment.read_bytes(), filename=name)
    other = f"{secrets.token_hex(8)}.txt"
    pdf.attachments[other] = pikepdf.AttachedFileSpec(pdf, b"text\n", filename=other)
    pdf.save(document)
    # Issue #6 moves attachments out of the root of the consume folder. It changes this path.
    extracted = paperless.consumed(name)
    skipped = paperless.consumed(other)

    result = paperless.pre_consume(document)

    assert result.returncode == 0, result.stderr.decode()
    assert extracted.read_bytes() == attachment.read_bytes()
    assert not skipped.exists()
