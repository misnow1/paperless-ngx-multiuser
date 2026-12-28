#!/bin/bash
set -e

/usr/src/paperless/scripts/removepassword.py
/usr/src/paperless/scripts/remove-blank-pages.sh
