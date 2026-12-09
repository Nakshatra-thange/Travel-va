#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
mkdir -p .native
archive=$(mktemp .native/silero.XXXXXX)
trap 'rm -f "$archive"' EXIT
curl --connect-timeout 10 --max-time 45 -fsSL https://raw.githubusercontent.com/snakers4/silero-vad/v6.2.1/src/silero_vad/data/silero_vad.onnx -o "$archive"
printf '%s  %s\n' 1a153a22f4509e292a94e67d6f9b85e8deb25b4988682b7e174c65279d8788e3 "$archive" | shasum -a 256 -c -
mv "$archive" .native/silero_vad.onnx
