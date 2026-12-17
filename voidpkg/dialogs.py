"""Adwaita dialogs for dry-run previews, search & install, repositories, and shortcuts."""

from __future__ import annotations

from typing import Callable, Dict, List, Set

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk, Pango

from voidpkg.models import PackageItem
from voidpkg.parser import DryRunSummary, RepoCatalogEntry, RepoInfo, format_bytes
from voidpkg.xbps_backend import XbpsBackend


def show_dry_run_dialog(
    parent: Gtk.Window,
    title: str,
    summary: DryRunSummary,
    on_confirm: Callable[[], None],
) -> None:
    """Present an Adw.AlertDialog summarizing a dry-run transaction before execution."""
    dialog = Adw.AlertDialog()
    dialog.set_heading(title)

    dl_str = format_bytes(summary.total_download_bytes)
    delta_str = format_bytes(summary.disk_delta_bytes, signed=True)
    body_lines = [
        f"Download size: {dl_str}   •   Disk space change: {delta_str}",
    ]
    if summary.needs_xbps_self_update:
        body_lines.append(
            "XBPS itself has an update. VoidPkg will upgrade xbps first "
            "and then complete the full system upgrade in the same session."
        )
    dialog.set_body("\n\n".join(body_lines))

    scrolled = Gtk.ScrolledWindow()
    scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
    scrolled.set_min_content_height(160)
    scrolled.set_max_content_height(320)
    scrolled.set_min_content_width(420)
    scrolled.add_css_class("frame")

    content_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
    content_box.set_margin_top(10)
    content_box.set_margin_bottom(10)
    content_box.set_margin_start(12)
    content_box.set_margin_end(12)

    sections = [
        ("Install", summary.to_install, "accent"),
        ("Upgrade", summary.to_upgrade, "warning"),
        ("Reinstall", summary.to_reinstall, "accent"),
        ("Downgrade", summary.to_downgrade, "warning"),
        ("Remove", summary.to_remove, "error"),
    ]

    for heading, items, css_class in sections:
        if not items:
            continue
        sec_label = Gtk.Label(label=f"{heading} ({len(items)})")
        sec_label.set_xalign(0.0)
        sec_label.add_css_class("heading")
        sec_label.add_css_class(css_class)
        content_box.append(sec_label)

        for item in items:
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            name_lbl = Gtk.Label(label=item.name)
            name_lbl.set_xalign(0.0)
            name_lbl.set_hexpand(True)
            name_lbl.set_ellipsize(Pango.EllipsizeMode.END)
            name_lbl.add_css_class("monospace")

            if item.action in ("update", "upgrade") and item.current_version:
                ver_text = f"{item.current_version} \u2192 {item.version}"
            else:
                ver_text = item.version
            ver_lbl = Gtk.Label(label=ver_text)
            ver_lbl.set_xalign(1.0)
            ver_lbl.add_css_class("dim-label")
            ver_lbl.add_css_class("monospace")

            row.append(name_lbl)
            row.append(ver_lbl)
            content_box.append(row)

    scrolled.set_child(content_box)
    dialog.set_extra_child(scrolled)

    dialog.add_response("cancel", "Cancel")
    dialog.add_response("apply", "Apply Changes")
    dialog.set_default_response("apply")
    dialog.set_close_response("cancel")

    if summary.to_remove and not (summary.to_install or summary.to_upgrade):
        dialog.set_response_appearance("apply", Adw.ResponseAppearance.DESTRUCTIVE)
    else:
        dialog.set_response_appearance("apply", Adw.ResponseAppearance.SUGGESTED)

    def _on_response(_dlg: Adw.AlertDialog, response: str) -> None:
        if response == "apply":
            on_confirm()

    dialog.connect("response", _on_response)
    dialog.present(parent)


def show_search_install_dialog(
    parent: Gtk.Window,
    catalog_by_name: Dict[str, PackageItem],
    backend: XbpsBackend,
    on_install_packages: Callable[[List[str]], None],
    initial_query: str = "",
) -> None:
    """Present a dedicated Search & Install dialog with single-click and multi-select install."""
    dialog = Adw.Dialog()
    dialog.set_title("Search & Install Packages")
    dialog.set_content_width(640)
    dialog.set_content_height(520)

    selected_pkgs: Set[str] = set()
    debounce_id = [0]

    toolbar_view = Adw.ToolbarView()
    header = Adw.HeaderBar()
    toolbar_view.add_top_bar(header)

    root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
    root.set_margin_top(12)
    root.set_margin_bottom(12)
    root.set_margin_start(14)
    root.set_margin_end(14)

    # Search controls row
    search_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    search_entry = Gtk.SearchEntry()
    search_entry.set_placeholder_text("Type a package name or keyword (e.g. firefox, ripgrep, gimp)…")
    search_entry.set_hexpand(True)

    query_repo_btn = Gtk.Button(label="Query Repos")
    query_repo_btn.set_tooltip_text("Run xbps-query -Rs directly against configured repositories")

    spinner = Gtk.Spinner()
    spinner.set_visible(False)

    search_row.append(search_entry)
    search_row.append(query_repo_btn)
    search_row.append(spinner)
    root.append(search_row)

    status_lbl = Gtk.Label(label="Type to search Void Linux repositories.")
    status_lbl.set_xalign(0.0)
    status_lbl.add_css_class("dim-label")
    status_lbl.add_css_class("caption")
    root.append(status_lbl)

    # Results list
    scrolled = Gtk.ScrolledWindow()
    scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
    scrolled.set_vexpand(True)
    scrolled.add_css_class("frame")

    results_box = Gtk.ListBox()
    results_box.set_selection_mode(Gtk.SelectionMode.NONE)
    results_box.add_css_class("boxed-list")
    scrolled.set_child(results_box)
    root.append(scrolled)

    # Footer for multi-package batch install
    footer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    selected_lbl = Gtk.Label(label="Select packages or click Install on any row.")
    selected_lbl.set_xalign(0.0)
    selected_lbl.set_hexpand(True)
    selected_lbl.add_css_class("dim-label")
    selected_lbl.add_css_class("caption")

    install_selected_btn = Gtk.Button(label="Install Selected")
    install_selected_btn.add_css_class("suggested-action")
    install_selected_btn.set_sensitive(False)

    footer.append(selected_lbl)
    footer.append(install_selected_btn)
    root.append(footer)

    def _update_footer() -> None:
        count = len(selected_pkgs)
        if count > 0:
            selected_lbl.set_text(f"{count} package(s) selected: {', '.join(sorted(selected_pkgs)[:4])}" + ("…" if count > 4 else ""))
            install_selected_btn.set_label(f"Install Selected ({count})")
            install_selected_btn.set_sensitive(True)
        else:
            selected_lbl.set_text("Select packages or click Install on any row.")
            install_selected_btn.set_label("Install Selected")
            install_selected_btn.set_sensitive(False)

    def _populate_results(matches: List[tuple[str, str, str, bool]], total_matches: int) -> None:
        while (child := results_box.get_first_child()) is not None:
            results_box.remove(child)

        if not matches:
            empty_row = Gtk.ListBoxRow()
            empty_row.set_activatable(False)
            lbl = Gtk.Label(label="No matching packages found.")
            lbl.set_margin_top(24)
            lbl.set_margin_bottom(24)
            lbl.add_css_class("dim-label")
            empty_row.set_child(lbl)
            results_box.append(empty_row)
            status_lbl.set_text("0 matching packages")
            return

        shown = len(matches)
        if total_matches > shown:
            status_lbl.set_text(f"Showing top {shown} of {total_matches:,} matching packages")
        else:
            status_lbl.set_text(f"{total_matches:,} matching package(s)")

        for name, version, desc, installed in matches:
            row = Gtk.ListBoxRow()
            row.set_activatable(False)

            hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            hbox.set_margin_top(6)
            hbox.set_margin_bottom(6)
            hbox.set_margin_start(10)
            hbox.set_margin_end(10)

            check = Gtk.CheckButton()
            check.set_valign(Gtk.Align.CENTER)
            check.set_sensitive(not installed)
            check.set_active(name in selected_pkgs)

            def _on_check_toggled(btn: Gtk.CheckButton, pkg: str = name) -> None:
                if btn.get_active():
                    selected_pkgs.add(pkg)
                else:
                    selected_pkgs.discard(pkg)
                _update_footer()

            check.connect("toggled", _on_check_toggled)
            hbox.append(check)

            info = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            info.set_hexpand(True)

            top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            name_lbl = Gtk.Label(label=name)
            name_lbl.set_xalign(0.0)
            name_lbl.set_ellipsize(Pango.EllipsizeMode.END)
            name_lbl.add_css_class("pkg-name")

            ver_lbl = Gtk.Label(label=version)
            ver_lbl.set_xalign(0.0)
            ver_lbl.set_ellipsize(Pango.EllipsizeMode.END)
            ver_lbl.add_css_class("pkg-version")
            ver_lbl.add_css_class("dim-label")
            ver_lbl.add_css_class("monospace")

            top.append(name_lbl)
            top.append(ver_lbl)

            desc_lbl = Gtk.Label(label=desc or "No description")
            desc_lbl.set_xalign(0.0)
            desc_lbl.set_ellipsize(Pango.EllipsizeMode.END)
            desc_lbl.add_css_class("dim-label")
            desc_lbl.add_css_class("caption")

            info.append(top)
            info.append(desc_lbl)
            hbox.append(info)

            if installed:
                pill = Gtk.Label(label="Installed")
                pill.set_valign(Gtk.Align.CENTER)
                pill.add_css_class("status-pill")
                pill.add_css_class("pill-installed")
                hbox.append(pill)
            else:
                inst_btn = Gtk.Button(label="Install")
                inst_btn.set_valign(Gtk.Align.CENTER)
                inst_btn.add_css_class("suggested-action")
                inst_btn.add_css_class("row-install-btn")

                def _on_install_one(_b: Gtk.Button, pkg: str = name) -> None:
                    dialog.close()
                    on_install_packages([pkg])

                inst_btn.connect("clicked", _on_install_one)
                hbox.append(inst_btn)

            row.set_child(hbox)
            results_box.append(row)

    def _run_in_memory_search(query: str) -> bool:
        debounce_id[0] = 0
        q = query.strip().lower()
        if not q:
            while (child := results_box.get_first_child()) is not None:
                results_box.remove(child)
            status_lbl.set_text("Type to search Void Linux repositories.")
            return False

        scored: List[tuple[int, str, str, str, bool]] = []
        for item in catalog_by_name.values():
            if item.name_lower == q:
                rank = 0
            elif item.name_lower.startswith(q):
                rank = 1
            elif q in item.name_lower:
                rank = 2
            elif q in item.desc_lower:
                rank = 3
            else:
                continue
            scored.append((rank, item.name, item.version, item.short_desc, item.installed))

        scored.sort(key=lambda t: (t[0], t[1]))
        top_matches = [(n, v, d, inst) for _, n, v, d, inst in scored[:120]]
        _populate_results(top_matches, len(scored))
        return False

    def _run_remote_query(_btn: Gtk.Button | None = None) -> None:
        q = search_entry.get_text().strip()
        if not q:
            status_lbl.set_text("Enter a package name or keyword to query repositories.")
            return
        spinner.set_visible(True)
        spinner.start()
        query_repo_btn.set_sensitive(False)
        status_lbl.set_text(f"Querying XBPS repositories for '{q}'…")

        def _on_remote_done(entries: List[RepoCatalogEntry], err: str) -> bool:
            spinner.stop()
            spinner.set_visible(False)
            query_repo_btn.set_sensitive(True)
            if err and not entries:
                status_lbl.set_text(f"Query error: {err}")
                return False
            matches = [
                (e.name, e.version, e.short_desc, e.installed)
                for e in entries[:150]
            ]
            _populate_results(matches, len(entries))
            return False

        backend.search_remote_async(
            q,
            lambda entries, err: GLib.idle_add(_on_remote_done, entries, err),
        )

    def _on_search_changed(entry: Gtk.SearchEntry) -> None:
        if debounce_id[0]:
            GLib.source_remove(debounce_id[0])
            debounce_id[0] = 0
        debounce_id[0] = GLib.timeout_add(100, _run_in_memory_search, entry.get_text())

    def _on_install_selected(_btn: Gtk.Button) -> None:
        if not selected_pkgs:
            return
        pkgs = sorted(selected_pkgs)
        dialog.close()
        on_install_packages(pkgs)

    search_entry.connect("search-changed", _on_search_changed)
    search_entry.connect("activate", lambda _e: _run_remote_query())
    query_repo_btn.connect("clicked", _run_remote_query)
    install_selected_btn.connect("clicked", _on_install_selected)

    toolbar_view.set_content(root)
    dialog.set_child(toolbar_view)
    dialog.present(parent)

    if initial_query.strip():
        search_entry.set_text(initial_query.strip())
    search_entry.grab_focus()


def show_confirm_dialog(
    parent: Gtk.Window,
    heading: str,
    body: str,
    confirm_label: str,
    destructive: bool,
    on_confirm: Callable[[], None],
) -> None:
    """Present a simple confirmation Adw.AlertDialog for maintenance actions."""
    dialog = Adw.AlertDialog()
    dialog.set_heading(heading)
    dialog.set_body(body)
    dialog.add_response("cancel", "Cancel")
    dialog.add_response("confirm", confirm_label)
    dialog.set_default_response("confirm")
    dialog.set_close_response("cancel")
    dialog.set_response_appearance(
        "confirm",
        Adw.ResponseAppearance.DESTRUCTIVE
        if destructive
        else Adw.ResponseAppearance.SUGGESTED,
    )

    def _on_response(_dlg: Adw.AlertDialog, response: str) -> None:
        if response == "confirm":
            on_confirm()

    dialog.connect("response", _on_response)
    dialog.present(parent)


def show_repositories_dialog(
    parent: Gtk.Window,
    repos: List[RepoInfo],
    error: str = "",
) -> None:
    """Present an Adw.Dialog listing active Void Linux XBPS repositories."""
    dialog = Adw.Dialog()
    dialog.set_title("Active Repositories")
    dialog.set_content_width(560)
    dialog.set_content_height(360)

    toolbar_view = Adw.ToolbarView()
    header = Adw.HeaderBar()
    toolbar_view.add_top_bar(header)

    if error:
        status = Adw.StatusPage()
        status.set_icon_name("dialog-error-symbolic")
        status.set_title("Unable to Read Repositories")
        status.set_description(error)
        toolbar_view.set_content(status)
    elif not repos:
        status = Adw.StatusPage()
        status.set_icon_name("network-server-symbolic")
        status.set_title("No Active Repositories")
        status.set_description("No XBPS repositories were reported by xbps-query -L.")
        toolbar_view.set_content(status)
    else:
        scrolled = Gtk.ScrolledWindow()
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)

        clamp = Adw.Clamp()
        clamp.set_margin_top(12)
        clamp.set_margin_bottom(12)
        clamp.set_margin_start(12)
        clamp.set_margin_end(12)

        group = Adw.PreferencesGroup()
        group.set_title("Configured XBPS Repositories")
        group.set_description(f"{len(repos)} active repository source(s)")

        for repo in repos:
            row = Adw.ActionRow()
            row.set_title(repo.url)
            row.set_subtitle(f"{repo.package_count:,} packages  •  {repo.signature}")
            row.set_title_selectable(True)
            icon = Gtk.Image.new_from_icon_name(
                "security-high-symbolic"
                if "signed" in repo.signature.lower()
                else "dialog-warning-symbolic"
            )
            row.add_prefix(icon)
            group.add(row)

        clamp.set_child(group)
        scrolled.set_child(clamp)
        toolbar_view.set_content(scrolled)

    dialog.set_child(toolbar_view)
    dialog.present(parent)


def show_shortcuts_dialog(parent: Gtk.Window) -> None:
    """Present a clean keyboard shortcuts reference dialog."""
    dialog = Adw.Dialog()
    dialog.set_title("Keyboard Shortcuts")
    dialog.set_content_width(440)
    dialog.set_content_height(430)

    toolbar_view = Adw.ToolbarView()
    toolbar_view.add_top_bar(Adw.HeaderBar())

    scrolled = Gtk.ScrolledWindow()
    scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)

    group = Adw.PreferencesGroup()
    group.set_margin_top(12)
    group.set_margin_bottom(12)
    group.set_margin_start(16)
    group.set_margin_end(16)

    shortcuts = [
        ("Focus Search", "Ctrl + F"),
        ("Search & Install Packages", "Ctrl + I"),
        ("Clear Search / Close Log", "Esc"),
        ("Refresh / Reload Catalog", "Ctrl + R"),
        ("Apply Queued Changes", "Ctrl + Enter"),
        ("Toggle Operation Log Drawer", "Ctrl + L"),
        ("Increase Font Size", "Ctrl + +"),
        ("Decrease Font Size", "Ctrl + -"),
        ("Reset Font Size", "Ctrl + 0"),
    ]
    for title, accel in shortcuts:
        row = Adw.ActionRow()
        row.set_title(title)
        badge = Gtk.Label(label=accel)
        badge.add_css_class("keycap-pill")
        badge.set_valign(Gtk.Align.CENTER)
        row.add_suffix(badge)
        group.add(row)

    scrolled.set_child(group)
    toolbar_view.set_content(scrolled)
    dialog.set_child(toolbar_view)
    dialog.present(parent)
