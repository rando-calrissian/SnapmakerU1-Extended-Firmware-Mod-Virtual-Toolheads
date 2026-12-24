#!/bin/bash
# Load /virtual-toolheads-card.js from Fluidd's index.html (once).
set -euo pipefail

ROOTFS_DIR="$1"
INDEX="$ROOTFS_DIR/home/lava/fluidd/index.html"
TAG='<script defer src="/virtual-toolheads-card.js"></script>'

if grep -qF "$TAG" "$INDEX"; then
  echo "virtual-toolheads-card already loaded"
  exit 0
fi

if ! grep -q '</body>' "$INDEX"; then
  echo "!! No </body> in $INDEX" >&2
  exit 1
fi

sed -i "s#</body>#    $TAG\n  </body>#" "$INDEX"
grep -qF "$TAG" "$INDEX"
