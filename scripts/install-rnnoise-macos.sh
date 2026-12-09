#!/bin/sh
set -eu

case "$(uname -s):$(uname -m)" in
  Darwin:arm64) ;;
  *) echo 'This RNNoise package is for native Apple Silicon macOS.' >&2; exit 1 ;;
esac
os_version=$(sw_vers -productVersion)
if [ "${os_version%%.*}" -lt 15 ]; then
  echo 'This prebuilt RNNoise library requires macOS 15 or later.' >&2
  exit 1
fi

cd "$(dirname "$0")/.."
scratch=$(mktemp -d)
trap 'rm -rf "$scratch"' EXIT
archive="$scratch/rnnoise.tbz2"
curl --connect-timeout 15 --max-time 60 -fsSL https://packages.macports.org/rnnoise/rnnoise-0.2_2.darwin_24.arm64.tbz2 -o "$archive"
printf '%s  %s\n' 'e8524ea2f25766beb5f5d4a3acc7c0c29b0115f5ff017ac697fb144be5bf3d48' "$archive" | shasum -a 256 -c -
tar -xjf "$archive" -C "$scratch" ./opt/local/lib/librnnoise.0.dylib ./opt/local/share/doc/rnnoise/COPYING
mkdir -p .native
install -m 644 "$scratch/opt/local/lib/librnnoise.0.dylib" .native/librnnoise.0.dylib
install -m 644 "$scratch/opt/local/share/doc/rnnoise/COPYING" .native/RNNoise-COPYING
