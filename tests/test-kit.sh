#!/bin/bash
# Compatibility entry for checkout detection, copy checks and --summary callers.
exec bash "$(dirname "$0")/default/test-kit.sh" "$@"
