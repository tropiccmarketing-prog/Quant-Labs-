#!/bin/bash
cd "$(dirname "$0")" || exit 1

for candidate in python3.14 python3.13 python3.12 python3.11 python3; do
  if command -v "$candidate" >/dev/null 2>&1 && "$candidate" -c 'import sys; sys.exit(sys.version_info < (3, 11))' 2>/dev/null; then
    exec "$candidate" tools/run_local.py "$@"
  fi
done

echo "Quant Lab requires Python 3.11 or newer."
echo "Install Python from https://www.python.org/downloads/macos/ and open this launcher again."
read -r -p "Press Return to close. "
exit 1
