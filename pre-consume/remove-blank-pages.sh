#!/bin/bash
# Find the blank pages of a PDF, and remove them when REMOVE_BLANK_PAGES is "true". Without it the
# script only logs, and does not change the file. Paperless stores the result as the original, so a
# removed page is lost. A page is blank only when each check shows it. A failed check keeps it.
set -e -o pipefail
# Ghostscript cannot open a file name that is not ASCII in the plain C locale.
export LC_ALL=C.UTF-8

IN="$DOCUMENT_WORKING_PATH"

# Ink is the sum of the four CMYK values that Ghostscript reports. In sample imports, scanned blank
# pages measured 0.19 or less, and pages to keep measured 1.7 or more. A page with a few lines of
# text can measure less than this limit, so the other checks are also necessary.
THRESHOLD=0.5

# Only "true" removes pages. Check the value here, so that each import shows a typing error.
REMOVE=${REMOVE_BLANK_PAGES:-false}
if [ "$REMOVE" != true ] && [ "$REMOVE" != false ]; then
  echo >&2 "REMOVE_BLANK_PAGES is not true or false: no page removed"
fi

WORK=$(mktemp -d)
# OUT is the folder for the new file. The script makes it only when there is a page to remove.
OUT=
trap 'rm -rf "$WORK" ${OUT:+"$OUT"}' EXIT

# Print the ink of page $1 for one page box. Fail when Ghostscript cannot measure the page.
# Ghostscript can exit 0 with no ink for a broken page, and then it prints a notice with "****".
ink_of() {
  local page=$1 output
  shift
  output=$(gs -o - -dFirstPage="$page" -dLastPage="$page" "$@" -sDEVICE=ink_cov "$IN" 2>&1) ||
    return 1
  [[ $output != *'****'* ]] || return 1
  awk '/CMYK OK/ { count++; sum = $1 + $2 + $3 + $4 }
       END { if (count != 1) exit 1; printf "%.5f\n", sum }' <<<"$output"
}

# Print the larger ink of page $1, on the full page or on the cropped page. A crop box hides most of
# the full page, so only the cropped page shows how much ink a reader sees.
measure() {
  local full cropped
  full=$(ink_of "$1") || return 1
  cropped=$(ink_of "$1" -dUseCropBox) || return 1
  awk -v a="$full" -v b="$cropped" 'BEGIN { print (a > b ? a : b) }'
}

# Each check below returns 0 when it finds content on page $1, 1 when it finds none, and 2 when it
# cannot tell.

# Text of the PDF itself. Invisible OCR text counts.
has_text() {
  local text
  text=$(pdftotext -f "$1" -l "$1" "$IN" - | tr -d '[:space:]') || return 2
  [ -n "$text" ]
}

# Ghostscript does not draw every annotation, so a typed note can measure as no ink. A link is not
# content.
has_annotation() {
  local found
  found=$(
    python3 -I - "$IN" "$1" <<'PYTHON'
import sys

import pikepdf

with pikepdf.open(sys.argv[1]) as pdf:
    annotations = pdf.pages[int(sys.argv[2]) - 1].obj.get("/Annots", [])
    print(sum(a.get("/Subtype") != "/Link" for a in annotations))
PYTHON
  ) || return 2
  [ "$found" != 0 ]
}

# A scan has no text of its own, and a few lines have little ink. OCR finds them. Punctuation alone
# does not count, because OCR can read dirt as punctuation.
has_ocr_text() {
  local text
  gs -q -o "$WORK/page.png" -dFirstPage="$1" -dLastPage="$1" -sDEVICE=pnggray -r300 "$IN" \
    >/dev/null 2>&1 || return 2
  text=$(tesseract "$WORK/page.png" - 2>/dev/null | tr -cd '[:alnum:]') || return 2
  [ -n "$text" ]
}

# Run check $1 on page $2. Succeed when it finds no content, else log why the page is kept. $3 is
# the ink of the page. $4 names the content, and $5 names the check.
passes() {
  local status=0
  "$1" "$2" || status=$?
  case $status in
    0) echo >&2 "Page $2 has ink $3 and $4: page kept" ;;
    1) return 0 ;;
    *) echo >&2 "Page $2: the $5 check failed: page kept" ;;
  esac
  return 1
}

# Succeed when page $1 is blank. Return 1 to keep it, and 2 when it cannot be measured.
is_blank() {
  local ink
  if ! ink=$(measure "$1"); then
    echo >&2 "Page $1 cannot be measured: page kept"
    return 2
  fi
  if awk -v ink="$ink" -v limit="$THRESHOLD" 'BEGIN { exit !(ink > limit) }'; then
    echo >&2 "Page $1 has ink $ink: page kept"
    return 1
  fi
  # OCR is the slow check, so it runs last.
  passes has_text "$1" "$ink" "text" "text" || return 1
  passes has_annotation "$1" "$ink" "an annotation" "annotation" || return 1
  passes has_ocr_text "$1" "$ink" "OCR text" "OCR" || return 1
  echo >&2 "Page $1 has ink $ink and no content: page is blank"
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
blank=()
unmeasured=0
for ((page = 1; page <= PAGES; page++)); do
  status=0
  is_blank "$page" || status=$?
  case $status in
    0) blank+=("$page") ;;
    2) unmeasured=1 kept+=("$page") ;;
    *) kept+=("$page") ;;
  esac
done

# Do not rewrite the file when there is nothing to remove, or when each page is blank.
if [ "${#blank[@]}" -eq 0 ]; then
  exit 0
fi
if [ "${#kept[@]}" -eq 0 ]; then
  echo >&2 "Each page is blank: no page removed"
  exit 0
fi
# A page that cannot be measured shows that the file is damaged. A rewrite of a damaged file can
# drop data that another tool could recover.
if [ "$unmeasured" -eq 1 ]; then
  echo >&2 "No page removed, because a page cannot be measured"
  exit 0
fi

if [ "$REMOVE" != true ]; then
  echo >&2 "Would remove pages: ${blank[*]}"
  exit 0
fi

# qpdf writes to a short name, because `--replace-input` adds to the name of the input. A long name
# then exceeds the limit of the file system. The folder is beside the input, so `mv` replaces the
# file in one step.
OUT=$(mktemp -d "$(dirname "$IN")/.qpdf-XXXXXXXX")
status=0
qpdf "$IN" --pages . "$(IFS=,; echo "${kept[*]}")" -- "$OUT/out.pdf" || status=$?
if [ "$status" -eq 3 ]; then
  echo >&2 "qpdf reported warnings"
elif [ "$status" -ne 0 ]; then
  exit "$status"
fi
mv -f "$OUT/out.pdf" "$IN"
echo >&2 "Removed pages: ${blank[*]}"
