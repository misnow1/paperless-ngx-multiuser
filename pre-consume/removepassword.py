#!/usr/bin/env python3

import os
import sys

import pikepdf

PASS_FILE_PATH = "/usr/src/paperless/scripts/passwords.txt"
CONSUME_PATH = "/usr/src/paperless/consume/"


def is_pdf(file_path: str) -> bool:
    return os.path.splitext(file_path.lower())[1] == ".pdf"


def is_pdf_encrypted(file_path: str) -> bool:
    try:
        with pikepdf.open(file_path) as pdf:
            return pdf.is_encrypted
    except Exception:
        return True


def pdf_has_attachments(file_path: str) -> bool:
    try:
        with pikepdf.open(file_path) as pdf:
            return len(pdf.attachments) > 0
    except Exception:
        return False


def unlock_pdf(file_path: str) -> None:
    password = None
    print("reading passwords")
    with open(PASS_FILE_PATH) as f:
        passwords = f.readlines()
    for p in passwords:
        password = p.strip()
        try:
            with pikepdf.open(file_path, password=password, allow_overwriting_input=True) as pdf:
                # print("password is working")
                print("unlocked succesfully")
                pdf.save(file_path, deterministic_id=True)
                break
        except pikepdf.PasswordError:
            print("password is not working")
            continue
    if password is None:
        print("empty password file")


def extract_pdf_attachments(file_path: str) -> None:
    with pikepdf.open(file_path) as pdf:
        ats = pdf.attachments
        for atm in ats:
            trg_filename = ats[atm].filename
            if is_pdf(trg_filename):
                trg_file_path = os.path.join(CONSUME_PATH, trg_filename)
                try:
                    with open(trg_file_path, "wb") as wb:
                        wb.write(ats[atm].obj["/EF"]["/F"].read_bytes())
                        print("saved: ", trg_file_path)
                except Exception:
                    print("error ", trg_file_path)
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

    if is_pdf_encrypted(src_file_path):
        print("decrypting pdf")
        unlock_pdf(src_file_path)
    else:
        print("not encrypted")

    if pdf_has_attachments(src_file_path):
        print("getting attachments")
        extract_pdf_attachments(src_file_path)
    else:
        print("no attachments")


if __name__ == "__main__":
    main()
