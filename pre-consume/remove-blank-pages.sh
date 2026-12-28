#!/bin/bash
# Remove blank pages from a PDF. Paperless stores the result as the original, so a removed page is
# lost. A page is removed only when each check shows that it is blank. A failed check keeps it.
set -e -o pipefail
export LC_ALL=C

IN="$DOCUMENT_WORKING_PATH"

# Ink is the sum of the four CMYK values that Ghostscript reports. In sample imports, scanned blank
# pages measured 0.19 or less. A born-digital page with little text can measure less than this
# limit, so the checks for text and annotations are also necessary.
THRESHOLD=0.5

# Print the ink of page $1. Fail when Ghostscript cannot measure the page. Ghostscript can exit 0
# with no ink for a broken page, and then it prints a notice with "****".
measure() {
  local output
  output=$(gs -o - -dFirstPage="$1" -dLastPage="$1" -sDEVICE=ink_cov "$IN" 2>&1) || return 1
  [[ $output != *'****'* ]] || return 1
  awk '/CMYK OK/ { count++; sum = $1 + $2 + $3 + $4 }
       END { if (count != 1) exit 1; printf "%.5f\n", sum }' <<<"$output"
}

# Succeed only when page $1 has no text. Invisible OCR text counts as text.
has_no_text() {
  local text
  text=$(pdftotext -f "$1" -l "$1" "$IN" - | tr -d '[:space:]') || return 1
  [ -z "$text" ]
}

# Succeed only when page $1 has no annotation other than a link. Ghostscript does not draw every
# annotation, so a typed note can measure as no ink.
has_no_annotation() {
  python3 -I - "$IN" "$1" <<'PYTHON'
import sys

import pikepdf

with pikepdf.open(sys.argv[1]) as pdf:
    annotations = pdf.pages[int(sys.argv[2]) - 1].obj.get("/Annots", [])
    sys.exit(any(a.get("/Subtype") != "/Link" for a in annotations))
PYTHON
}

# Succeed when page $1 is blank. Log the reason to keep or remove it.
is_blank() {
  local ink
  if ! ink=$(measure "$1"); then
    echo >&2 "Page $1 cannot be measured: page kept"
  elif awk -v ink="$ink" -v limit="$THRESHOLD" 'BEGIN { exit !(ink > limit) }'; then
    echo >&2 "Page $1 has ink $ink: page kept"
  elif ! has_no_text "$1"; then
    echo >&2 "Page $1 has ink $ink and text: page kept"
  elif ! has_no_annotation "$1"; then
    echo >&2 "Page $1 has ink $ink and an annotation: page kept"
  else
    echo >&2 "Page $1 has ink $ink: page removed"
    return 0
  fi
  return 1
}

TYPE=$(file -b "$IN")
if [ "${TYPE%%,*}" != "PDF document" ]; then
  echo >&2 "Skipping $IN - non PDF [$TYPE]."
  exit 0
fi

# qpdf selects the pages, so it also counts them. Status 3 means that it reported warnings.
status=0
PAGES=$(qpdf --show-npages "$IN") || status=$?
if [ "$status" -ne 0 ] && [ "$status" -ne 3 ]; then
  exit "$status"
fi
if ! [[ $PAGES =~ ^[0-9]+$ ]]; then
  echo >&2 "Cannot count the pages of $IN"
  exit 1
fi
echo >&2 "Total pages $PAGES"

kept=()
for ((page = 1; page <= PAGES; page++)); do
  is_blank "$page" || kept+=("$page")
done

# Do not rewrite the file when there is nothing to remove, or when each page is blank.
if [ "${#kept[@]}" -eq "$PAGES" ] || [ "${#kept[@]}" -eq 0 ]; then
  exit 0
fi

status=0
qpdf "$IN" --replace-input --pages . "$(IFS=,; echo "${kept[*]}")" -- || status=$?
if [ "$status" -eq 3 ]; then
  echo >&2 "qpdf reported warnings and removed the blank pages"
elif [ "$status" -ne 0 ]; then
  exit "$status"
fi
