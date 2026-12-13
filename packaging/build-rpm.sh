#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VERSION="$(grep -m1 '^version' "$ROOT/Cargo.toml" | cut -d'"' -f2)"
OUT_DIR="$ROOT/dist"
SKIP_BUILD=0
STAGE_ONLY=0

while [ $# -gt 0 ]; do
  case "$1" in
    --out-dir)
      OUT_DIR="$2"
      shift 2
      ;;
    --skip-build)
      SKIP_BUILD=1
      shift
      ;;
    --stage-only)
      STAGE_ONLY=1
      shift
      ;;
    *)
      echo "Unknown option: $1" >&2
      exit 1
      ;;
  esac
done

if [ "$SKIP_BUILD" -eq 0 ]; then
  (cd "$ROOT" && cargo build --release)
fi

WORK_DIR="$(mktemp -d)"
trap 'rm -rf "$WORK_DIR"' EXIT

mkdir -p "$WORK_DIR"/{BUILD,RPMS,SOURCES,SPECS,SRPMS}
sed "s/^Version:.*/Version:        $VERSION/" "$ROOT/packaging/agyfiles.spec" > "$WORK_DIR/SPECS/agyfiles.spec"

if [ "$STAGE_ONLY" -eq 1 ]; then
  echo "Staged RPM spec cleanly at $WORK_DIR/SPECS/agyfiles.spec (cleaned on exit)"
  exit 0
fi

command -v rpmbuild >/dev/null 2>&1 || { echo "Error: rpmbuild not found." >&2; exit 1; }
rpmbuild -bb \
  --define "_topdir $WORK_DIR" \
  --define "_sourcedir $ROOT" \
  "$WORK_DIR/SPECS/agyfiles.spec"

mkdir -p "$OUT_DIR"
find "$WORK_DIR/RPMS" -name '*.rpm' -exec cp {} "$OUT_DIR/" \;
echo "Built RPM in $OUT_DIR"
