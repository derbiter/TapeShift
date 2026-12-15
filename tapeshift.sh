#!/bin/bash
# Preserve the historical entry point on macOS and Linux.
set -e
script="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/tapeshift.py"
for python in python3 /opt/homebrew/bin/python3 /usr/local/bin/python3; do
    if "$python" -c 'import sys; sys.exit(sys.version_info < (3, 10))' 2>/dev/null; then
        exec "$python" "$script" "$@"
    fi
done
echo "TapeShift requires Python 3.10 or newer." >&2
exit 2
