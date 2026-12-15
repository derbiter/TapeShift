#!/bin/bash
# Preserve the historical entry point on macOS and Linux.
exec python3 "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/tapeshift.py" "$@"
