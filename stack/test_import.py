"""Import a PDF through a user's consume folder of a throwaway Paperless stack."""

from pathlib import Path

import pikepdf

from stack.conftest import Stack
from tests.test_pre_consume import BLANK, INKED, make_pdf, page_widths


def test_import_runs_the_scripts_and_assigns_the_owner(stack: Stack, tmp_path: Path) -> None:
    scan = tmp_path / "scan.pdf"
    password = stack.project.pdf_password
    encryption = pikepdf.Encryption(owner=password, user=password)
    make_pdf([(500, INKED), (510, BLANK), (520, INKED)]).save(scan, encryption=encryption)

    stack.consume("alice", "stack-import.pdf", scan.read_bytes())
    document = stack.wait_for_document("stack-import")

    assert document["owner"] == stack.users["alice"]
    original = tmp_path / "original.pdf"
    original.write_bytes(stack.api.download_original(document["id"]))
    with pikepdf.open(original) as pdf:
        assert not pdf.is_encrypted
    assert page_widths(original) == [500, 520]
    # The README says that the log of the container shows the lines of the script.
    assert b"Removed pages: 2" in stack.project.compose("logs", "--no-color", "webserver")


def test_an_attachment_gets_the_owner_of_its_pdf(stack: Stack, tmp_path: Path) -> None:
    # The widths differ from the other test, so Paperless does not see a duplicate.
    attachment = tmp_path / "attachment.pdf"
    make_pdf([(530, INKED)]).save(attachment)
    carrier = tmp_path / "carrier.pdf"
    pdf = make_pdf([(540, INKED)])
    name = "stack-attachment.pdf"
    pdf.attachments[name] = pikepdf.AttachedFileSpec(pdf, attachment.read_bytes(), filename=name)
    pdf.save(carrier)

    stack.consume("alice", "stack-carrier.pdf", carrier.read_bytes())

    assert stack.wait_for_document("stack-carrier")["owner"] == stack.users["alice"]
    assert stack.wait_for_document("stack-attachment")["owner"] == stack.users["alice"]
