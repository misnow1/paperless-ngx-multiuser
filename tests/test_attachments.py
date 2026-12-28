"""PDF attachments become files in the consume folder."""

import secrets
from pathlib import Path

import pikepdf

from tests.conftest import Paperless
from tests.test_pre_consume import INKED, make_pdf
from tests.test_unlock import broken_pikepdf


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


def test_a_broken_attachment_does_not_fail_the_import(paperless: Paperless, tmp_path: Path) -> None:
    name = f"{secrets.token_hex(8)}.pdf"
    document = tmp_path / "carrier.pdf"
    pdf = make_pdf([(500, INKED)])
    pdf.attachments[name] = pikepdf.AttachedFileSpec(pdf, b"x", filename=name)
    del pdf.attachments[name].obj["/EF"]
    pdf.save(document)
    paperless.consumed(name)

    result = paperless.pre_consume(document)

    assert result.returncode == 0, result.stderr.decode()
    assert b"error " in result.stdout
    assert b"/EF" in result.stdout


def test_an_error_between_attachments_does_not_fail_the_import(
    paperless: Paperless, tmp_path: Path
) -> None:
    name = f"{secrets.token_hex(8)}.pdf"
    document = tmp_path / "carrier.pdf"
    pdf = make_pdf([(500, INKED)])
    pdf.attachments[name] = pikepdf.AttachedFileSpec(pdf, b"x", filename=name)
    pdf.save(document)

    tools = broken_pikepdf(tmp_path, "AttachedFileSpec.filename")
    result = paperless.pre_consume(document, tools=tools)

    assert result.returncode == 0, result.stderr.decode()
    assert "cannot extract the attachments: broken for the test" in result.stderr.decode()
