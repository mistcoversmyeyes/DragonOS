#!/bin/sh
set -eu
HERE=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
ROOT=$(CDPATH='' cd -- "$HERE/../../../../../.." && pwd)
exec python3 "$HERE/controller.py" "$ROOT" "$@"
