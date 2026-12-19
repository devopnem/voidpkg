# VoidPkg

Fast, lightweight, native GTK4 / Libadwaita XBPS package manager for **Void Linux (`x86_64-musl`)** with GNOME.

- **Version:** `1.4.1`
- **App ID:** `io.github.voidpkg.Manager`
- **Binary:** `voidpkg`
- **Privileged Helper:** `/usr/local/bin/voidpkg-helper` (via `pkexec` + Polkit)
- **Dependencies:** Pure Python 3 standard library + Void Linux GNOME system packages (zero pip packages, zero Electron/WebKit, zero `systemd` or `PackageKit`).

## Features

- **Instant Virtualized Browsing:** Uses `Gtk.ListView` backed by `Gio.ListStore`, `Gtk.CustomFilter`, `Gtk.FilterListModel`, `Gtk.SortListModel`, and `Gtk.SingleSelection` to browse and search all 15,000+ Void packages with zero lag.
- **Select & Batch Update Packages:** Check individual packages (or click **Select All**) in the **Updates** view and click **Upgrade Selected (N)** to upgrade multiple chosen packages with their required dependencies in a single dry-run-previewed XBPS transaction.
- **Single-Package Upgrade (with Dependencies):** Upgrade any individual upgradable package along with its required dependencies (`xbps-install -u <pkg>`) directly from its list row, detail pane, or batch queue—always previewed via an unprivileged dry-run dialog first.
- **Updates Sorted by Latest Date:** In the **Updates** view, sort available updates by **Latest Date** (newest build date first), **Oldest Date**, or **Name (A–Z)** using the inline sort dropdown; update build dates are fetched asynchronously in the background and shown directly on each row.
- **Search & Install Packages:** Install uninstalled packages directly from any list row, switch from any filtered tab to all repositories in one click, or open the dedicated **Install…** (`Ctrl+I`) dialog to search (in-memory or via live `xbps-query -Rs`) and install single or multiple packages together.
- **Persistent Font Size Scaling:** Adjust app font size live (`11 px`–`24 px`) using the **Aa** HeaderBar menu or `Ctrl++` / `Ctrl+-` / `Ctrl+0`, saved automatically in `~/.config/voidpkg/config.json`.
- **Concurrent Bulk Loading:** Fetches installed, manual, orphan, held, upgradable, and repository catalog data in parallel background threads and updates the UI via `GLib.idle_add()`.
- **Views & Badges:** All Packages, Installed, Manual, Updates, Orphans, Held, and Queue.
- **Lazy Package Details:** Overview metadata, clickable Runtime & Reverse Dependencies, and a virtualized searchable Installed Files list loaded on demand.
- **Dry-Run Previews & XBPS Self-Update Rule:** Every install, remove, reinstall, orphan cleanup, or system upgrade runs an unprivileged dry-run preview in an `Adw.AlertDialog` first. Full system upgrades automatically detect if `xbps` itself needs an update and run `xbps-install -yu xbps` before `xbps-install -Suy` in the same privileged session.
- **Single-Auth Polkit Helper:** Strictly whitelisted subcommands, strict package name validation, `shell=False` everywhere, and live line-by-line output streaming in a collapsible Operation Log drawer.

## Requirements on Void Linux

Install the system libraries (most are already present on Void Linux GNOME):

```sh
sudo xbps-install -S python3 python3-gobject gtk4 libadwaita polkit xbps
```

Make sure `dbus` and `polkitd` runit services are enabled:

```sh
sudo ln -sf /etc/sv/dbus /var/service/
sudo ln -sf /etc/sv/polkitd /var/service/
```

## Installation

```sh
chmod +x install.sh uninstall.sh bin/voidpkg bin/voidpkg-helper
sudo ./install.sh
```

This installs:
- `/usr/local/bin/voidpkg`
- `/usr/local/bin/voidpkg-helper`
- `/usr/local/share/voidpkg/voidpkg/*.py`
- `/usr/local/share/applications/io.github.voidpkg.Manager.desktop`
- `/usr/share/polkit-1/actions/io.github.voidpkg.Manager.policy`

## Running

Launch **VoidPkg** from GNOME Applications, or run from a terminal:

```sh
voidpkg
```

You can also test directly from the source directory without installing:

```sh
./bin/voidpkg
```

## Keyboard Shortcuts

| Shortcut | Action |
| --- | --- |
| `Ctrl+F` | Focus package search |
| `Ctrl+I` | Open Search & Install dialog |
| `Esc` | Clear search / close log drawer |
| `Ctrl+R` | Refresh package catalog |
| `Ctrl+Enter` | Apply queued changes |
| `Ctrl+L` | Toggle operation log drawer |
| `Ctrl++` | Increase app font size |
| `Ctrl+-` | Decrease app font size |
| `Ctrl+0` | Reset app font size |

## Uninstallation

```sh
sudo ./uninstall.sh
```

## Running Unit Tests

```sh
python3 -m unittest discover -s tests -v
```
