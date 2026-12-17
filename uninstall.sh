#!/bin/sh
set -eu

PREFIX="${PREFIX:-/usr/local}"
POLKIT_DIR="/usr/share/polkit-1/actions"

if [ "$(id -u)" -ne 0 ]; then
    echo "Error: uninstall.sh must be run as root (e.g. sudo ./uninstall.sh)." >&2
    exit 1
fi

echo "Removing VoidPkg from ${PREFIX}..."

rm -f "${PREFIX}/bin/voidpkg"
rm -f "${PREFIX}/bin/voidpkg-helper"
rm -rf "${PREFIX}/share/voidpkg"
rm -f "${PREFIX}/share/applications/io.github.voidpkg.Manager.desktop"
rm -f "${POLKIT_DIR}/io.github.voidpkg.Manager.policy"

if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database "${PREFIX}/share/applications" >/dev/null 2>&1 || true
fi

echo "VoidPkg uninstalled."
