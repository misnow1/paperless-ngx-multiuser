#!/usr/bin/env python3

import os
import sys

import pikepdf

PASS_FILE_PATH = "/usr/src/paperless/scripts/passwords.txt"
CONSUME_PATH = "/usr/src/paperless/consume/"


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


def extract_pdf_attachments(file_path: str) -> None:
    with pikepdf.open(file_path) as pdf:
        ats = pdf.attachments
        for atm in ats:
            attachment = ats[atm]
            trg_filename = attachment.filename
            if is_pdf(trg_filename):
                trg_file_path = os.path.join(CONSUME_PATH, trg_filename)
                try:
                    with open(trg_file_path, "wb") as wb:
                        wb.write(attachment.obj["/EF"]["/F"].read_bytes())
                        print("saved: ", trg_file_path)
                except Exception as error:
                    print("error ", trg_file_path, error)
                    continue
            else:
                print("skipped: ", trg_filename)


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
            extract_pdf_attachments(src_file_path)
        except Exception as error:
            print(f"cannot extract the attachments: {error}", file=sys.stderr)
    else:
        print("no attachments")


if __name__ == "__main__":
    main()
