#!/usr/bin/env bash
# Build "The Fischer Man": download Stockfish, apply the patches, compile.
#
#   engine/build.sh                      # default: Stockfish sf_17.1, native CPU
#   SF_REF=sf_18 engine/build.sh         # another tag / branch
#   ARCH=x86-64-avx2 engine/build.sh     # explicit architecture (see `make help`)
#   PGO=1 engine/build.sh                # profile-guided build (~10-20 % faster)
#   SF_SRC=~/Stockfish engine/build.sh   # use an existing checkout instead of cloning
#
# Output: engine/bin/fischer-man
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SF_REF="${SF_REF:-sf_17.1}"
BUILD_DIR="${BUILD_DIR:-$HERE/build}"
SF_SRC="${SF_SRC:-$BUILD_DIR/Stockfish}"
ARCH="${ARCH:-native}"
COMP="${COMP:-}"
JOBS="${JOBS:-$( (nproc || sysctl -n hw.ncpu) 2>/dev/null || echo 2)}"
EXE_NAME="fischer-man"

need() { command -v "$1" >/dev/null 2>&1 || { echo "error: '$1' is required but not installed." >&2; exit 1; }; }
need git; need make; need python3
command -v g++ >/dev/null 2>&1 || command -v clang++ >/dev/null 2>&1 || { echo "error: a C++17 compiler (g++ or clang++) is required." >&2; exit 1; }
command -v curl >/dev/null 2>&1 || command -v wget >/dev/null 2>&1 || { echo "error: curl or wget is required (Stockfish downloads its NNUE nets)." >&2; exit 1; }

if [ ! -d "$SF_SRC/src" ]; then
    echo "==> Cloning Stockfish ($SF_REF) into $SF_SRC"
    mkdir -p "$(dirname "$SF_SRC")"
    git clone --depth 1 --branch "$SF_REF" https://github.com/official-stockfish/Stockfish "$SF_SRC"
else
    echo "==> Using existing Stockfish checkout: $SF_SRC"
fi

echo "==> Applying The Fischer Man patches"
python3 "$HERE/apply_patches.py" "$SF_SRC/src"

echo "==> Compiling (ARCH=$ARCH, jobs=$JOBS)"
cd "$SF_SRC/src"
TARGET="build"
[ "${PGO:-0}" = "1" ] && TARGET="profile-build"
MAKE_ARGS=(-j"$JOBS" "$TARGET" "ARCH=$ARCH" "EXE=$EXE_NAME")
[ -n "$COMP" ] && MAKE_ARGS+=("COMP=$COMP")
make "${MAKE_ARGS[@]}"

mkdir -p "$HERE/bin"
cp "$EXE_NAME" "$HERE/bin/$EXE_NAME"
strip "$HERE/bin/$EXE_NAME" 2>/dev/null || true

echo "==> Verifying UCI options"
if printf 'uci\nquit\n' | "$HERE/bin/$EXE_NAME" | grep -q 'OpponentMode'; then
    echo "OK: $HERE/bin/$EXE_NAME exposes FischerAggression / AntiHumanContempt / OpponentMode"
else
    echo "error: built binary does not expose the Fischer options" >&2
    exit 1
fi
