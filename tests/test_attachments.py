"""PDF attachments become files beside their PDF, in the consume folder of the user."""

import secrets
import subprocess
from pathlib import Path

import pikepdf
import pytest

from tests.conftest import CONSUME, Paperless
from tests.test_pre_consume import INKED, make_pdf
from tests.test_unlock import broken_pikepdf, failure, patched_python

DATA = b"%PDF-1.7 attached\n"
# The errors of a file system that has no hard links.
NO_HARD_LINKS = failure("os.link", "OSError(errno.EOPNOTSUPP, 'no hard links')")
# Another program writes `x.pdf` after the script chose the name, just before it takes it.
LATE_SCAN = """
def take(real, source, target):
    if os.path.basename(target) == 'x.pdf':
        pathlib.Path(target).write_bytes(b'SCAN')
    real(source, target)
os.link = lambda source, target, real=os.link: take(real, source, target)
"""


def carrier(tmp_path: Path, attachments: dict[str, bytes]) -> Path:
    """Return a new PDF with a file for each name in `attachments`."""
    document = tmp_path / "carrier.pdf"
    pdf = make_pdf([(500, INKED)])
    for name, data in attachments.items():
        pdf.attachments[name] = pikepdf.AttachedFileSpec(pdf, data, filename=name)
    pdf.save(document)
    return document


def files(folder: Path) -> dict[str, bytes]:
    """Return each file below `folder`, hidden ones also."""
    found = (path for path in folder.rglob("*") if path.is_file())
    return {str(path.relative_to(folder)): path.read_bytes() for path in found}


def run(
    paperless: Paperless, document: Path, source: Path | None, tools: Path | None = None
) -> subprocess.CompletedProcess[bytes]:
    """Run the scripts. An attachment problem never fails the import."""
    result = paperless.pre_consume(document, source=source, tools=tools)
    assert result.returncode == 0, result.stderr.decode()
    return result


def test_only_a_pdf_attachment_is_extracted(paperless: Paperless, tmp_path: Path) -> None:
    folder = paperless.user_folder()
    document = carrier(tmp_path, {"invoice.pdf": DATA, "notes.txt": b"text\n"})

    run(paperless, document, folder / "scan.pdf")

    assert files(CONSUME) == {"alice/invoice.pdf": DATA}


def test_a_subfolder_of_the_user_keeps_its_attachments(
    paperless: Paperless, tmp_path: Path
) -> None:
    folder = paperless.user_folder() / "taxes"
    folder.mkdir()
    document = carrier(tmp_path, {"invoice.pdf": DATA})

    run(paperless, document, folder / "scan.pdf")

    assert files(CONSUME) == {"alice/taxes/invoice.pdf": DATA}


@pytest.mark.parametrize(
    ("name", "saved"),
    [
        ("../x.pdf", "x.pdf"),
        ("{tmp}/x.pdf", "x.pdf"),
        ("..\\x.pdf", "x.pdf"),
        ("._x.pdf", "_x.pdf"),
    ],
)
def test_only_the_base_name_is_used(
    paperless: Paperless, tmp_path: Path, name: str, saved: str
) -> None:
    folder = paperless.user_folder()
    document = carrier(tmp_path, {name.format(tmp=tmp_path): DATA})

    run(paperless, document, folder / "scan.pdf")

    assert files(CONSUME) == {f"alice/{saved}": DATA}
    assert not (tmp_path / "x.pdf").exists()


def test_an_attachment_never_overwrites_a_file(paperless: Paperless, tmp_path: Path) -> None:
    folder = paperless.user_folder()
    (folder / "x.pdf").write_bytes(b"first")
    document = carrier(tmp_path, {"a/x.pdf": DATA + b"a", "b/x.pdf": DATA + b"b"})

    run(paperless, document, folder / "scan.pdf")

    assert files(folder) == {"x.pdf": b"first", "x (1).pdf": DATA + b"a", "x (2).pdf": DATA + b"b"}


def test_a_file_that_is_already_there_is_not_copied(paperless: Paperless, tmp_path: Path) -> None:
    folder = paperless.user_folder()
    (folder / "x.pdf").write_bytes(DATA)
    document = carrier(tmp_path, {"x.pdf": DATA})

    result = run(paperless, document, folder / "scan.pdf")

    assert files(folder) == {"x.pdf": DATA}
    assert b"already there" in result.stdout


def test_a_name_that_is_too_long_leaves_no_file(paperless: Paperless, tmp_path: Path) -> None:
    folder = paperless.user_folder()
    document = carrier(tmp_path, {"a" * 256 + ".pdf": DATA, "good.pdf": DATA})

    result = run(paperless, document, folder / "scan.pdf")

    assert files(folder) == {"good.pdf": DATA}
    assert b"File name too long" in result.stdout


def test_a_file_that_appears_at_the_last_moment_is_kept(
    paperless: Paperless, tmp_path: Path
) -> None:
    folder = paperless.user_folder()
    document = carrier(tmp_path, {"x.pdf": DATA})
    tools = patched_python(tmp_path, LATE_SCAN)

    run(paperless, document, folder / "scan.pdf", tools=tools)

    assert files(folder) == {"x.pdf": b"SCAN", "x (1).pdf": DATA}


# A network mount can report EACCES, or the 524 that Linux NFS uses for "not supported".
@pytest.mark.parametrize("code", ["errno.EOPNOTSUPP", "errno.EPERM", "errno.EACCES", "524"])
def test_without_hard_links_a_file_is_still_saved_and_none_is_overwritten(
    paperless: Paperless, tmp_path: Path, code: str
) -> None:
    folder = paperless.user_folder()
    (folder / "x.pdf").write_bytes(b"first")
    document = carrier(tmp_path, {"x.pdf": DATA})
    tools = patched_python(tmp_path, failure("os.link", f"OSError({code}, 'no hard links')"))

    run(paperless, document, folder / "scan.pdf", tools=tools)

    assert files(folder) == {"x.pdf": b"first", "x (1).pdf": DATA}


@pytest.mark.parametrize(
    "patch",
    [
        failure("os.link", "OSError(errno.EIO, 'broken for the test')"),
        NO_HARD_LINKS + "\n" + failure("os.replace", "OSError('broken for the test')"),
    ],
    ids=["link", "rename"],
)
def test_a_failed_save_leaves_no_file(paperless: Paperless, tmp_path: Path, patch: str) -> None:
    folder = paperless.user_folder()
    document = carrier(tmp_path, {"x.pdf": DATA})
    tools = patched_python(tmp_path, patch)

    result = run(paperless, document, folder / "scan.pdf", tools=tools)

    assert files(folder) == {}
    assert b"broken for the test" in result.stdout


def test_a_name_cannot_add_a_line_to_the_log(paperless: Paperless, tmp_path: Path) -> None:
    folder = paperless.user_folder()
    document = carrier(tmp_path, {"a\nforged.pdf": DATA, "b\nforged.txt": b"text\n"})

    result = run(paperless, document, folder / "scan.pdf")

    assert files(folder) == {"aforged.pdf": DATA}
    log = (result.stdout + result.stderr).decode()
    assert not [line for line in log.splitlines() if line.startswith("forged")]


@pytest.mark.parametrize("where", ["consume root", "scratch", "sibling folder", "not set"])
def test_a_source_without_a_user_folder_extracts_nothing(
    paperless: Paperless, tmp_path: Path, where: str
) -> None:
    name = f"{secrets.token_hex(8)}.pdf"
    document = carrier(tmp_path, {name: DATA})
    source = None
    if where == "consume root":
        source = CONSUME / "scan.pdf"
    elif where == "scratch":
        source = tmp_path / "scan.pdf"
    elif where == "sibling folder":
        source = paperless.folder(CONSUME.with_name("consume-other")) / "scan.pdf"
    before = sorted(tmp_path.rglob("*.pdf"))

    result = run(paperless, document, source)

    assert f"not extracted: {name}: the source is not in a user folder".encode() in result.stdout
    assert files(CONSUME) == {}
    assert sorted(tmp_path.rglob("*.pdf")) == before
    if where == "sibling folder":
        assert files(CONSUME.with_name("consume-other")) == {}


def test_a_broken_attachment_does_not_fail_the_import(paperless: Paperless, tmp_path: Path) -> None:
    folder = paperless.user_folder()
    document = tmp_path / "carrier.pdf"
    pdf = make_pdf([(500, INKED)])
    for name in ("a-broken.pdf", "b-good.pdf"):
        pdf.attachments[name] = pikepdf.AttachedFileSpec(pdf, DATA, filename=name)
    del pdf.attachments["a-broken.pdf"].obj["/EF"]
    pdf.save(document)

    result = run(paperless, document, folder / "scan.pdf")

    assert files(folder) == {"b-good.pdf": DATA}
    assert b"error " in result.stdout
    assert b"/EF" in result.stdout


def test_an_attachment_with_an_unreadable_name_does_not_fail_the_import(
    paperless: Paperless, tmp_path: Path
) -> None:
    folder = paperless.user_folder()
    document = carrier(tmp_path, {"x.pdf": DATA})
    tools = broken_pikepdf(tmp_path, "AttachedFileSpec.filename")

    result = run(paperless, document, folder / "scan.pdf", tools=tools)

    assert files(folder) == {}
    assert b"error 'x.pdf': broken for the test" in result.stdout


def test_attachments_that_cannot_be_listed_do_not_fail_the_import(
    paperless: Paperless, tmp_path: Path
) -> None:
    folder = paperless.user_folder()
    document = carrier(tmp_path, {"x.pdf": DATA})
    tools = patched_python(tmp_path, failure("pikepdf._core.Attachments.__iter__"))

    result = run(paperless, document, folder / "scan.pdf", tools=tools)

    assert files(folder) == {}
    assert b"cannot extract the attachments: broken for the test" in result.stderr


def test_a_file_that_cannot_be_read_is_not_taken_as_the_same(
    paperless: Paperless, tmp_path: Path
) -> None:
    folder = paperless.user_folder()
    (folder / "x.pdf").write_bytes(DATA)
    document = carrier(tmp_path, {"x.pdf": DATA})
    tools = patched_python(tmp_path, failure("pathlib.Path.read_bytes", "OSError()"))

    run(paperless, document, folder / "scan.pdf", tools=tools)

    assert files(folder) == {"x.pdf": DATA, "x (1).pdf": DATA}


def test_an_empty_attachment_is_not_saved(paperless: Paperless, tmp_path: Path) -> None:
    folder = paperless.user_folder()
    document = carrier(tmp_path, {"empty.pdf": b""})

    result = run(paperless, document, folder / "scan.pdf")

    assert files(folder) == {}
    assert b"not extracted: empty.pdf: it is empty" in result.stdout
