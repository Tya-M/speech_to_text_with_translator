#!/bin/bash
# Russian Voice Translator - Launch Script

cd "$(dirname "$0")" || exit 1
export PATH="$PWD/.runtime/bin:/usr/local/bin:/opt/homebrew/bin:$PATH"
export DYLD_LIBRARY_PATH="$PWD/.runtime/lib${DYLD_LIBRARY_PATH:+:$DYLD_LIBRARY_PATH}"
exec "$PWD/venv/bin/python" main.py
