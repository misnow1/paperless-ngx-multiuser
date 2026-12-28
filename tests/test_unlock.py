"""A PDF that no password opens fails the import, and the log says why. No password is logged."""

import secrets
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pikepdf
import pytest

from tests.conftest import IMAGE_PYTHON, PASSWORDS, Paperless
from tests.test_pre_consume import INKED, make_pdf, page_widths

# The start of a JPEG file, which `file` reads as an image.
JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"
# Each way to have no usable password file, and the words that the log must have for it.
FILE_PROBLEMS = {
    "missing": "cannot read the password file",
    "directory": "cannot read the password file",
    "empty": "is empty",
    "blank lines": "is empty",
    "not UTF-8": "is not UTF-8",
    "NUL": "has a NUL character",
}
# A blank line opens a PDF with no user password, so "blank lines" has its own test for that case.
OTHER_FILE_PROBLEMS = [problem for problem in FILE_PROBLEMS if problem != "blank lines"]


@contextmanager
def password_file(paperless: Paperless, problem: str) -> Iterator[str]:
    """Make the password file have `problem`. Yield a secret that is in the file, if it has text."""
    secret = secrets.token_hex(16)
    if problem == "directory":
        PASSWORDS.mkdir()
    elif problem != "missing":
        content = {
            "empty": b"",
            "blank lines": b"\n  \n",
            "not UTF-8": secret.encode() + b"\xff\n",
            "NUL": secret.encode() + b"\x00\n",
        }[problem]
        paperless.set_passwords()
        PASSWORDS.write_bytes(content)
    try:
        yield secret
    finally:
        if PASSWORDS.is_dir():
            PASSWORDS.rmdir()


def locked_pdf(path: Path, user: str) -> bytes:
    """Save an encrypted PDF and return its bytes. An empty `user` opens it without a password."""
    encryption = pikepdf.Encryption(owner=secrets.token_hex(16), user=user)
    make_pdf([(500, INKED), (520, INKED)]).save(path, encryption=encryption)
    return path.read_bytes()


def broken_pikepdf(tmp_path: Path, member: str) -> Path:
    """Return tools with a python3 whose pikepdf raises at `member`, as for some damaged files.

    No file that the tests can make fails there each time.
    """
    tools = tmp_path / "tools"
    tools.mkdir()
    (tools / "broken.py").write_text(
        "import runpy, sys\n"
        "import pikepdf\n"
        "def fail(*args, **kwargs):\n"
        "    raise pikepdf.PdfError('broken for the test')\n"
        f"pikepdf.{member} = {'property(fail)' if member.endswith('filename') else 'fail'}\n"
        "sys.argv = sys.argv[1:]\n"
        "runpy.run_path(sys.argv[0], run_name='__main__')\n"
    )
    # The blank-page script runs `python3 -I`, which stays as it is.
    (tools / "python3").write_text(
        f'#!/bin/sh\n[ "$1" = -I ] && exec {IMAGE_PYTHON} "$@"\n'
        f"exec {IMAGE_PYTHON} '{tools / 'broken.py'}' \"$@\"\n"
    )
    (tools / "python3").chmod(0o755)
    return tools


def output(result: subprocess.CompletedProcess[bytes]) -> str:
    return (result.stdout + result.stderr).decode(errors="replace")


def test_no_password_that_works_fails_the_import(paperless: Paperless, tmp_path: Path) -> None:
    document = tmp_path / "locked.pdf"
    before = locked_pdf(document, secrets.token_hex(16))
    wrong = [secrets.token_hex(16), secrets.token_hex(16)]
    paperless.set_passwords(wrong[0], "", wrong[1])

    result = paperless.pre_consume(document)

    assert result.returncode != 0
    assert "no configured password opens this encrypted PDF (2 tried)" in result.stderr.decode()
    assert document.read_bytes() == before
    assert not any(password in output(result) for password in wrong)


@pytest.mark.parametrize("problem", FILE_PROBLEMS)
def test_an_unusable_password_file_is_reported(
    paperless: Paperless, tmp_path: Path, problem: str
) -> None:
    document = tmp_path / "locked.pdf"
    before = locked_pdf(document, secrets.token_hex(16))

    with password_file(paperless, problem) as secret:
        result = paperless.pre_consume(document)

    assert result.returncode != 0
    assert FILE_PROBLEMS[problem] in result.stderr.decode()
    assert str(PASSWORDS) in result.stderr.decode()
    assert secret not in output(result)
    assert document.read_bytes() == before


def test_the_wrapper_stops_at_the_step_that_fails(paperless: Paperless, tmp_path: Path) -> None:
    document = tmp_path / "locked.pdf"
    locked_pdf(document, secrets.token_hex(16))
    paperless.set_passwords(secrets.token_hex(16))
    # The next step starts with `file`. This one records that it ran.
    marker = tmp_path / "next-step-ran"
    tools = tmp_path / "tools"
    tools.mkdir()
    (tools / "file").write_text(f"#!/bin/sh\n: > '{marker}'\necho data\n")
    (tools / "file").chmod(0o755)

    result = paperless.pre_consume(document, tools=tools)

    assert result.returncode != 0
    assert not marker.exists()


def test_a_successful_run_is_not_traced_and_logs_no_password(
    paperless: Paperless, tmp_path: Path
) -> None:
    document = tmp_path / "locked.pdf"
    password = secrets.token_hex(16)
    locked_pdf(document, password)
    paperless.set_passwords(password)

    result = paperless.pre_consume(document)

    assert result.returncode == 0, result.stderr.decode()
    assert not [line for line in result.stderr.decode().splitlines() if line.startswith("+ ")]
    assert password not in output(result)


@pytest.mark.parametrize("problem", ["wrong password", *OTHER_FILE_PROBLEMS])
def test_a_pdf_that_opens_without_a_password_still_imports(
    paperless: Paperless, tmp_path: Path, problem: str
) -> None:
    document = tmp_path / "owner-only.pdf"
    before = locked_pdf(document, "")

    if problem == "wrong password":
        paperless.set_passwords(secrets.token_hex(16))
        result = paperless.pre_consume(document, remove=None)
    else:
        with password_file(paperless, problem) as secret:
            result = paperless.pre_consume(document, remove=None)
        assert secret not in output(result)

    assert result.returncode == 0, result.stderr.decode()
    assert "left encrypted" in result.stderr.decode()
    assert document.read_bytes() == before


def test_a_blank_line_decrypts_a_pdf_with_no_user_password(
    paperless: Paperless, tmp_path: Path
) -> None:
    document = tmp_path / "owner-only.pdf"
    locked_pdf(document, "")
    paperless.set_passwords(secrets.token_hex(16), "")

    result = paperless.pre_consume(document)

    assert result.returncode == 0, result.stderr.decode()
    with pikepdf.open(document) as pdf:
        assert not pdf.is_encrypted


def test_a_pdf_that_is_not_encrypted_needs_no_password_file(
    paperless: Paperless, tmp_path: Path
) -> None:
    document = tmp_path / "plain.pdf"
    make_pdf([(500, INKED), (520, INKED)]).save(document)

    result = paperless.pre_consume(document)

    assert result.returncode == 0, result.stderr.decode()
    assert page_widths(document) == [500, 520]


def test_a_file_that_is_not_a_pdf_passes_with_a_pdf_name(
    paperless: Paperless, tmp_path: Path
) -> None:
    document = tmp_path / "photo.pdf"
    document.write_bytes(JPEG)

    result = paperless.pre_consume(document)

    assert result.returncode == 0, result.stderr.decode()
    assert "cannot read the PDF" in result.stderr.decode()
    assert document.read_bytes() == JPEG


def test_a_damaged_pdf_fails_without_a_password_message(
    paperless: Paperless, tmp_path: Path
) -> None:
    document = tmp_path / "damaged.pdf"
    document.write_bytes(b"%PDF-1.7\njunk\n")

    result = paperless.pre_consume(document)

    assert result.returncode != 0
    assert "password" not in result.stderr.decode()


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


def test_a_failed_save_fails_the_import_of_a_locked_pdf(
    paperless: Paperless, tmp_path: Path
) -> None:
    document = tmp_path / "locked.pdf"
    password = secrets.token_hex(16)
    before = locked_pdf(document, password)
    paperless.set_passwords(password)

    result = paperless.pre_consume(document, tools=broken_pikepdf(tmp_path, "Pdf.save"))

    assert result.returncode != 0
    assert "broken for the test" in result.stderr.decode()
    assert document.read_bytes() == before


def test_a_failed_save_does_not_fail_a_pdf_that_opens_without_a_password(
    paperless: Paperless, tmp_path: Path
) -> None:
    document = tmp_path / "owner-only.pdf"
    before = locked_pdf(document, "")
    paperless.set_passwords("")

    result = paperless.pre_consume(
        document, tools=broken_pikepdf(tmp_path, "Pdf.save"), remove=None
    )

    assert result.returncode == 0, result.stderr.decode()
    assert "broken for the test" in result.stderr.decode()
    assert "left encrypted" in result.stderr.decode()
    assert document.read_bytes() == before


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
