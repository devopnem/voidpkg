#!/bin/sh
set -eu

PREFIX="${PREFIX:-/usr/local}"
POLKIT_DIR="/usr/share/polkit-1/actions"
SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"

if [ "$(id -u)" -ne 0 ]; then
    echo "Error: install.sh must be run as root (e.g. sudo ./install.sh)." >&2
    exit 1
fi

echo "Installing VoidPkg to ${PREFIX}..."

install -d "${PREFIX}/bin"
install -d "${PREFIX}/share/voidpkg/voidpkg"
install -d "${PREFIX}/share/applications"
install -d "${POLKIT_DIR}"

# Install Python package modules
install -m 0644 "${SCRIPT_DIR}"/voidpkg/*.py "${PREFIX}/share/voidpkg/voidpkg/"

# Install executables
install -m 0755 "${SCRIPT_DIR}/bin/voidpkg" "${PREFIX}/bin/voidpkg"
install -m 0755 "${SCRIPT_DIR}/bin/voidpkg-helper" "${PREFIX}/bin/voidpkg-helper"

# Install desktop entry and Polkit policy
install -m 0644 "${SCRIPT_DIR}/data/io.github.voidpkg.Manager.desktop" \
    "${PREFIX}/share/applications/io.github.voidpkg.Manager.desktop"
install -m 0644 "${SCRIPT_DIR}/data/io.github.voidpkg.Manager.policy" \
    "${POLKIT_DIR}/io.github.voidpkg.Manager.policy"

# Update desktop database if available
if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database "${PREFIX}/share/applications" >/dev/null 2>&1 || true
fi

echo "VoidPkg installed successfully. Run 'voidpkg' or launch VoidPkg from GNOME."
