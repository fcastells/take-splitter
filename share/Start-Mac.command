#!/bin/bash
# Double-click this file to start Take Splitter.
cd "$(dirname "$0")"
export PATH="$PATH:/opt/homebrew/bin:/usr/local/bin"
echo "Starting Take Splitter. Your browser will open by itself."
echo "Keep this window open while you work; close it to stop the program."
echo
if ! command -v python3 >/dev/null 2>&1; then
  echo "Python 3 was not found. Install it from https://www.python.org/downloads/ and try again."
else
  python3 take_splitter.py "$@"
fi
echo
read -n 1 -s -r -p "Press any key to close this window."
