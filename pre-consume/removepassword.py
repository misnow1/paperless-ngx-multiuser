#!/usr/bin/env python3

import errno
import os
import secrets
import sys
from pathlib import Path

import pikepdf

PASS_FILE_PATH = "/usr/src/paperless/scripts/passwords.txt"
CONSUME_PATH = "/usr/src/paperless/consume/"
# The errors of a file system that cannot make a hard link. A network mount can report EACCES, and
# Linux NFS can report ENOTSUPP (524), which the errno module does not have.
NO_HARD_LINKS = (errno.EPERM, errno.EACCES, errno.EOPNOTSUPP, errno.ENOSYS, 524)


class PasswordFileError(Exception):
    """The password file cannot be used. The message has no password."""


def is_pdf(file_path: str) -> bool:
    return os.path.splitext(file_path.lower())[1] == ".pdf"


def pdf_has_attachments(file_path: str) -> bool:
    try:
        with pikepdf.open(file_path) as pdf:
            return len(pdf.attachments) > 0
    except Exception as error:
        print(f"cannot look for attachments: {error}", file=sys.stderr)
        return False


def read_passwords() -> list[str]:
    """Return each line of the password file. A blank line is the empty password."""
    # A message must not have the text of the file, so it never has the text of a decoding error.
    try:
        with open(PASS_FILE_PATH, encoding="utf-8") as f:
            passwords = [line.strip() for line in f]
    except OSError as error:
        reason = f"cannot read the password file {PASS_FILE_PATH}: {error.strerror}"
        raise PasswordFileError(reason) from None
    except UnicodeDecodeError:
        raise PasswordFileError(f"the password file {PASS_FILE_PATH} is not UTF-8") from None
    if any("\0" in password for password in passwords):
        raise PasswordFileError(f"the password file {PASS_FILE_PATH} has a NUL character")
    return passwords


def try_passwords(file_path: str, passwords: list[str]) -> bool:
    """Decrypt the file with the first password that opens it."""
    for password in passwords:
        try:
            with pikepdf.open(file_path, password=password, allow_overwriting_input=True) as pdf:
                pdf.save(file_path, deterministic_id=True)
        except pikepdf.PasswordError:
            continue
        print("decrypted successfully")
        return True
    return False


def decrypt_locked_pdf(file_path: str) -> None:
    """Decrypt a PDF that needs a password. Stop the import when that is not possible."""
    try:
        passwords = read_passwords()
    except PasswordFileError as error:
        sys.exit(str(error))
    tried = sum(1 for password in passwords if password)
    if not tried:
        sys.exit(f"the password file {PASS_FILE_PATH} is empty")
    if not try_passwords(file_path, passwords):
        sys.exit(f"no configured password opens this encrypted PDF ({tried} tried)")


def decrypt_open_pdf(file_path: str) -> None:
    """Try to decrypt a PDF that opens without a password. It can be imported as it is."""
    decrypted = False
    try:
        decrypted = try_passwords(file_path, read_passwords())
    except PasswordFileError as error:
        print(error, file=sys.stderr)
    except Exception as error:
        # Some damaged files open, but cannot be decrypted or saved. The file is then unchanged.
        print(f"cannot decrypt this PDF: {error}", file=sys.stderr)
    if not decrypted:
        print("this PDF opens without a password: left encrypted", file=sys.stderr)


def decrypt(file_path: str) -> None:
    try:
        with pikepdf.open(file_path) as pdf:
            encrypted = pdf.is_encrypted
    except pikepdf.PasswordError:
        print("decrypting pdf")
        decrypt_locked_pdf(file_path)
        return
    except Exception as error:
        # The file can be of another type. The next step checks that, and fails on a damaged PDF.
        print(f"cannot read the PDF: {error}", file=sys.stderr)
        return
    if encrypted:
        print("decrypting pdf")
        decrypt_open_pdf(file_path)
    else:
        print("not encrypted")


def target_folder(source: str | None) -> Path | None:
    """Return the folder of the file being consumed, if that is a user folder."""
    if not source:
        return None
    folder = Path(source).resolve().parent
    root = Path(CONSUME_PATH).resolve()
    if folder == root or not folder.is_relative_to(root):
        return None
    return folder


def safe_name(filename: str) -> str:
    """Return the base name of an attachment name. It cannot name a hidden file or a path."""
    base = filename.replace("\\", "/").rsplit("/", 1)[-1]
    # The log has one line for each message, so a name must not have a line break.
    return "".join(c for c in base if c.isprintable()).lstrip(".")


def has_content(path: Path, data: bytes) -> bool:
    """Report whether the file has this data. A file that cannot be read does not."""
    try:
        return path.is_file() and path.read_bytes() == data
    except OSError:
        return False


def give_name(partial: Path, target: Path) -> None:
    """Give the file the name `target`. Raise FileExistsError when the name is in use."""
    try:
        os.link(partial, target)
        return
    except OSError as error:
        if error.errno not in NO_HARD_LINKS:
            raise
    # Without hard links, take the name with an empty file, then rename over it. A file that another
    # program writes to the name between these two steps is lost.
    target.open("xb").close()
    try:
        os.replace(partial, target)
    except BaseException:
        target.unlink(missing_ok=True)
        raise


def publish(partial: Path, folder: Path, name: str, data: bytes) -> None:
    """Give the file a free name, unless a file already has the name and the data."""
    stem, suffix = os.path.splitext(name)
    number = 0
    while True:
        target = folder / (f"{stem} ({number}){suffix}" if number else name)
        try:
            give_name(partial, target)
        except FileExistsError:
            if has_content(target, data):
                print("already there: ", target)
                return
            number += 1
            continue
        print("saved: ", target)
        return


def save_attachment(folder: Path, name: str, data: bytes) -> None:
    """Save the data under a free name. It never overwrites a file where hard links work."""
    # Paperless ignores a `._` name, so it never reads a half-written file.
    partial = folder / f"._{secrets.token_hex(16)}.pdf"
    try:
        with partial.open("xb") as file:
            file.write(data)
        publish(partial, folder, name, data)
    finally:
        partial.unlink(missing_ok=True)


def extract_attachment(pdf: pikepdf.Pdf, key: str, folder: Path | None) -> None:
    attachment = pdf.attachments[key]
    name = safe_name(attachment.filename)
    if not is_pdf(name):
        print("skipped: ", name)
    elif folder is None:
        print(f"not extracted: {name}: the source is not in a user folder")
    else:
        data = attachment.obj["/EF"]["/F"].read_bytes()
        # Paperless never imports an empty file, so it would stay in the folder.
        if data:
            save_attachment(folder, name, data)
        else:
            print(f"not extracted: {name}: it is empty")


def extract_pdf_attachments(file_path: str, folder: Path | None) -> None:
    with pikepdf.open(file_path) as pdf:
        for key in pdf.attachments:
            # One attachment that fails does not stop the others.
            try:
                extract_attachment(pdf, key, folder)
            except Exception as error:
                print(f"error {key!r}: {error}")


def main() -> None:
    src_file_path = os.environ.get("DOCUMENT_WORKING_PATH")

    if src_file_path is None:
        print("no file path")
        sys.exit(0)

    if not is_pdf(src_file_path):
        print("not pdf")
        sys.exit(0)

    decrypt(src_file_path)

    if pdf_has_attachments(src_file_path):
        print("getting attachments")
        # An attachment that cannot be extracted stays in the PDF, so the import goes on.
        try:
            folder = target_folder(os.environ.get("DOCUMENT_SOURCE_PATH"))
            extract_pdf_attachments(src_file_path, folder)
        except Exception as error:
            print(f"cannot extract the attachments: {error}", file=sys.stderr)
    else:
        print("no attachments")


if __name__ == "__main__":
    main()
