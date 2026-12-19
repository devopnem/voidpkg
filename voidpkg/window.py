"""Main Adwaita application window for VoidPkg."""

from __future__ import annotations

from typing import Dict, List, Optional, Set, Tuple

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Gdk", "4.0")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango

from voidpkg import APP_NAME, __version__
from voidpkg.config import (
    DEFAULT_FONT_SIZE,
    DEFAULT_UPDATES_SORT,
    MAX_FONT_SIZE,
    MIN_FONT_SIZE,
)
from voidpkg.dialogs import (
    show_confirm_dialog,
    show_dry_run_dialog,
    show_repositories_dialog,
    show_search_install_dialog,
    show_shortcuts_dialog,
)
from voidpkg.models import FilterView, PackageItem, QueueAction, UpdateSortOrder
from voidpkg.parser import DryRunSummary, RepoInfo
from voidpkg.xbps_backend import CatalogSnapshot, LazyDetailBundle, XbpsBackend

SIDEBAR_ITEMS: List[Tuple[FilterView, str, str]] = [
    (FilterView.ALL, "All Packages", "package-x-generic-symbolic"),
    (FilterView.INSTALLED, "Installed", "emblem-ok-symbolic"),
    (FilterView.MANUAL, "Manual", "applications-system-symbolic"),
    (FilterView.UPDATES, "Updates", "software-update-available-symbolic"),
    (FilterView.ORPHANS, "Orphans", "user-trash-symbolic"),
    (FilterView.HELD, "Held", "changes-prevent-symbolic"),
    (FilterView.QUEUE, "Queue", "view-list-symbolic"),
]

UPDATES_SORT_CHOICES: List[Tuple[UpdateSortOrder, str]] = [
    (UpdateSortOrder.LATEST, "Sort: Latest Date"),
    (UpdateSortOrder.OLDEST, "Sort: Oldest Date"),
    (UpdateSortOrder.NAME, "Sort: Name (A\u2013Z)"),
]


class VoidPkgWindow(Adw.ApplicationWindow):
    """Primary desktop window with virtualized ListView, lazy details, and log drawer."""

    def __init__(self, app: Adw.Application) -> None:
        super().__init__(application=app, title=APP_NAME)
        self.set_default_size(1180, 760)
        self.set_size_request(820, 560)

        self._backend = XbpsBackend()

        # In-memory indexed package store
        self._store = Gio.ListStore.new(PackageItem)
        self._items_by_name: Dict[str, PackageItem] = {}
        self._index_by_name: Dict[str, int] = {}
        self._installed_versions: Dict[str, str] = {}
        self._queue: Dict[str, QueueAction] = {}
        self._selected_updates: Set[str] = set()
        self._bound_rows: Set[Gtk.Box] = set()
        self._counts: Dict[str, int] = {v.value: 0 for v in FilterView}

        # Filter & sort state
        self._active_view: FilterView = FilterView.ALL
        self._search_text: str = ""
        self._search_debounce_id: int = 0
        self._updates_sort: UpdateSortOrder = UpdateSortOrder(
            getattr(app, "updates_sort", DEFAULT_UPDATES_SORT)
        )
        self._dates_request_seq: int = 0

        # Detail pane state
        self._selected_name: Optional[str] = None
        self._detail_request_seq: int = 0
        self._files_model = Gtk.StringList.new([])
        self._files_filter_text: str = ""

        # Virtualized pipeline:
        # Gio.ListStore -> Gtk.FilterListModel -> Gtk.SortListModel -> Gtk.SingleSelection
        self._custom_filter = Gtk.CustomFilter.new(self._filter_func)
        self._filter_model = Gtk.FilterListModel.new(self._store, self._custom_filter)
        self._custom_sorter = Gtk.CustomSorter.new(self._sort_func)
        self._sort_model = Gtk.SortListModel.new(self._filter_model, self._custom_sorter)
        self._selection_model = Gtk.SingleSelection.new(self._sort_model)
        self._selection_model.set_autoselect(False)
        self._selection_model.set_can_unselect(True)
        self._selection_model.connect("notify::selected-item", self._on_selection_changed)

        # Sidebar badge widgets
        self._sidebar_badges: Dict[FilterView, Gtk.Label] = {}
        self._sidebar_rows: Dict[FilterView, Gtk.ListBoxRow] = {}

        self._build_actions()
        self._build_ui()
        self._install_shortcuts()

        # Defer bulk catalog loading until after window is shown for <0.5s startup
        GLib.idle_add(self.refresh_catalog)

    # ------------------------------------------------------------------
    # Actions & Keyboard Shortcuts
    # ------------------------------------------------------------------

    def _build_actions(self) -> None:
        actions = [
            ("search-install", self._on_action_search_install),
            ("sync-repos", self._on_action_sync_repos),
            ("remove-orphans", self._on_action_remove_orphans),
            ("clean-cache", self._on_action_clean_cache),
            ("pkgdb-check", self._on_action_pkgdb_check),
            ("reconfigure-all", self._on_action_reconfigure_all),
            ("view-repos", self._on_action_view_repos),
            ("show-shortcuts", self._on_action_shortcuts),
            ("show-about", self._on_action_about),
        ]
        for name, cb in actions:
            act = Gio.SimpleAction.new(name, None)
            act.connect("activate", cb)
            self.add_action(act)

    def _install_shortcuts(self) -> None:
        controller = Gtk.EventControllerKey.new()
        controller.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        controller.connect("key-pressed", self._on_key_pressed)
        self.add_controller(controller)

    def _on_key_pressed(
        self,
        _controller: Gtk.EventControllerKey,
        keyval: int,
        _keycode: int,
        state: Gdk.ModifierType,
    ) -> bool:
        ctrl = bool(state & Gdk.ModifierType.CONTROL_MASK)
        if ctrl and keyval in (Gdk.KEY_f, Gdk.KEY_F):
            self._search_entry.grab_focus()
            self._search_entry.select_region(0, -1)
            return True
        if ctrl and keyval in (Gdk.KEY_i, Gdk.KEY_I):
            self._open_search_install_dialog()
            return True
        if ctrl and keyval in (Gdk.KEY_r, Gdk.KEY_R):
            self.refresh_catalog()
            return True
        if ctrl and keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
            if self._queue and not self._backend.is_busy:
                self._apply_queue()
            return True
        if ctrl and keyval in (Gdk.KEY_l, Gdk.KEY_L):
            self._toggle_log_drawer()
            return True
        if ctrl and keyval in (Gdk.KEY_plus, Gdk.KEY_equal, Gdk.KEY_KP_Add):
            self._adjust_font_size(1)
            return True
        if ctrl and keyval in (Gdk.KEY_minus, Gdk.KEY_KP_Subtract):
            self._adjust_font_size(-1)
            return True
        if ctrl and keyval in (Gdk.KEY_0, Gdk.KEY_KP_0):
            self._set_font_size(DEFAULT_FONT_SIZE)
            return True
        if keyval == Gdk.KEY_Escape:
            if self._search_entry.get_text():
                self._search_entry.set_text("")
                return True
            if self._log_revealer.get_reveal_child():
                self._log_revealer.set_reveal_child(False)
                return True
        return False

    # ------------------------------------------------------------------
    # Font Size Controls
    # ------------------------------------------------------------------

    def _current_font_size(self) -> int:
        app = self.get_application()
        return getattr(app, "font_size", DEFAULT_FONT_SIZE)

    def _set_font_size(self, size: int) -> None:
        app = self.get_application()
        if app is not None and hasattr(app, "set_font_size"):
            applied = app.set_font_size(size)
            self._sync_font_size_controls(applied)

    def _adjust_font_size(self, delta: int) -> None:
        self._set_font_size(self._current_font_size() + delta)

    def _sync_font_size_controls(self, size: int) -> None:
        self._font_size_lbl.set_text(f"{size} px")
        self._font_dec_btn.set_sensitive(size > MIN_FONT_SIZE)
        self._font_inc_btn.set_sensitive(size < MAX_FONT_SIZE)
        self._font_reset_btn.set_sensitive(size != DEFAULT_FONT_SIZE)

    def _build_font_popover(self) -> Gtk.Popover:
        popover = Gtk.Popover()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_margin_top(10)
        box.set_margin_bottom(10)
        box.set_margin_start(12)
        box.set_margin_end(12)

        title = Gtk.Label(label="App Font Size")
        title.set_xalign(0.0)
        title.add_css_class("heading")
        box.append(title)

        stepper = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        stepper.add_css_class("linked")

        self._font_dec_btn = Gtk.Button.new_from_icon_name("value-decrease-symbolic")
        self._font_dec_btn.set_tooltip_text("Decrease Font Size (Ctrl+-)")
        self._font_dec_btn.connect("clicked", lambda _b: self._adjust_font_size(-1))

        self._font_size_lbl = Gtk.Label()
        self._font_size_lbl.set_width_chars(6)
        self._font_size_lbl.set_xalign(0.5)
        self._font_size_lbl.add_css_class("monospace")

        self._font_inc_btn = Gtk.Button.new_from_icon_name("value-increase-symbolic")
        self._font_inc_btn.set_tooltip_text("Increase Font Size (Ctrl++)")
        self._font_inc_btn.connect("clicked", lambda _b: self._adjust_font_size(1))

        stepper.append(self._font_dec_btn)
        stepper.append(self._font_size_lbl)
        stepper.append(self._font_inc_btn)

        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        row.append(stepper)

        self._font_reset_btn = Gtk.Button(label="Reset")
        self._font_reset_btn.set_tooltip_text("Reset to Default Font Size (Ctrl+0)")
        self._font_reset_btn.connect("clicked", lambda _b: self._set_font_size(DEFAULT_FONT_SIZE))
        row.append(self._font_reset_btn)

        box.append(row)
        popover.set_child(box)

        self._sync_font_size_controls(self._current_font_size())
        return popover

    # ------------------------------------------------------------------
    # UI Construction
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        self._toast_overlay = Adw.ToastOverlay()
        self.set_content(self._toast_overlay)

        self._split_view = Adw.OverlaySplitView()
        self._split_view.set_min_sidebar_width(200)
        self._split_view.set_max_sidebar_width(250)
        self._split_view.set_sidebar_width_fraction(0.20)
        self._toast_overlay.set_child(self._split_view)

        self._split_view.set_sidebar(self._build_sidebar())
        self._split_view.set_content(self._build_main_content())

    def _build_sidebar(self) -> Gtk.Widget:
        toolbar = Adw.ToolbarView()

        sidebar_header = Adw.HeaderBar()
        sidebar_header.set_show_end_title_buttons(False)
        title_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        icon = Gtk.Image.new_from_icon_name("system-software-install-symbolic")
        title_lbl = Gtk.Label(label=APP_NAME)
        title_lbl.add_css_class("heading")
        title_box.append(icon)
        title_box.append(title_lbl)
        sidebar_header.set_title_widget(title_box)
        toolbar.add_top_bar(sidebar_header)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)

        scrolled = Gtk.ScrolledWindow()
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scrolled.set_vexpand(True)

        self._sidebar_list = Gtk.ListBox()
        self._sidebar_list.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self._sidebar_list.add_css_class("navigation-sidebar")
        self._sidebar_list.connect("row-selected", self._on_sidebar_row_selected)

        for view, label_text, icon_name in SIDEBAR_ITEMS:
            row = Gtk.ListBoxRow()
            row._filter_view = view  # type: ignore[attr-defined]

            hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            hbox.set_margin_top(6)
            hbox.set_margin_bottom(6)
            hbox.set_margin_start(6)
            hbox.set_margin_end(6)

            img = Gtk.Image.new_from_icon_name(icon_name)
            lbl = Gtk.Label(label=label_text)
            lbl.set_xalign(0.0)
            lbl.set_hexpand(True)

            badge = Gtk.Label(label="0")
            badge.add_css_class("count-badge")
            badge.set_valign(Gtk.Align.CENTER)

            hbox.append(img)
            hbox.append(lbl)
            hbox.append(badge)
            row.set_child(hbox)

            self._sidebar_badges[view] = badge
            self._sidebar_rows[view] = row
            self._sidebar_list.append(row)

        scrolled.set_child(self._sidebar_list)
        box.append(scrolled)

        footer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        footer.set_margin_top(8)
        footer.set_margin_bottom(10)
        footer.set_margin_start(10)
        footer.set_margin_end(10)

        self._sidebar_upgrade_btn = Gtk.Button(label="Upgrade System")
        self._sidebar_upgrade_btn.add_css_class("suggested-action")
        self._sidebar_upgrade_btn.set_visible(False)
        self._sidebar_upgrade_btn.connect("clicked", lambda _b: self._start_system_upgrade())

        self._sidebar_apply_queue_btn = Gtk.Button(label="Apply Queue (0)")
        self._sidebar_apply_queue_btn.add_css_class("suggested-action")
        self._sidebar_apply_queue_btn.set_visible(False)
        self._sidebar_apply_queue_btn.connect("clicked", lambda _b: self._apply_queue())

        footer.append(self._sidebar_upgrade_btn)
        footer.append(self._sidebar_apply_queue_btn)
        box.append(footer)

        toolbar.set_content(box)
        self._sidebar_list.select_row(self._sidebar_rows[FilterView.ALL])
        return toolbar

    def _build_main_content(self) -> Gtk.Widget:
        toolbar = Adw.ToolbarView()

        header = Adw.HeaderBar()

        toggle_sidebar_btn = Gtk.ToggleButton()
        toggle_sidebar_btn.set_icon_name("sidebar-show-symbolic")
        toggle_sidebar_btn.set_tooltip_text("Toggle Sidebar")
        toggle_sidebar_btn.set_active(True)
        toggle_sidebar_btn.connect(
            "toggled",
            lambda btn: self._split_view.set_show_sidebar(btn.get_active()),
        )
        self._split_view.connect(
            "notify::show-sidebar",
            lambda sv, _p: toggle_sidebar_btn.set_active(sv.get_show_sidebar()),
        )
        header.pack_start(toggle_sidebar_btn)

        self._refresh_btn = Gtk.Button.new_from_icon_name("view-refresh-symbolic")
        self._refresh_btn.set_tooltip_text("Reload Package Catalog (Ctrl+R)")
        self._refresh_btn.connect("clicked", lambda _b: self.refresh_catalog())
        header.pack_start(self._refresh_btn)

        self._search_install_btn = Gtk.Button()
        si_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        si_box.append(Gtk.Image.new_from_icon_name("list-add-symbolic"))
        si_box.append(Gtk.Label(label="Install…"))
        self._search_install_btn.set_child(si_box)
        self._search_install_btn.set_tooltip_text("Search & Install Packages (Ctrl+I)")
        self._search_install_btn.add_css_class("suggested-action")
        self._search_install_btn.connect("clicked", lambda _b: self._open_search_install_dialog())
        header.pack_start(self._search_install_btn)

        self._loading_spinner = Gtk.Spinner()
        self._loading_spinner.set_visible(False)
        header.pack_start(self._loading_spinner)

        self._search_entry = Gtk.SearchEntry()
        self._search_entry.set_placeholder_text("Search Void packages (Ctrl+F)…")
        self._search_entry.set_hexpand(True)
        self._search_entry.set_size_request(260, -1)
        self._search_entry.connect("search-changed", self._on_search_changed)
        header.set_title_widget(self._search_entry)

        menu_btn = Gtk.MenuButton()
        menu_btn.set_icon_name("open-menu-symbolic")
        menu_btn.set_tooltip_text("Maintenance & Tools")
        menu_btn.set_menu_model(self._build_maintenance_menu())
        header.pack_end(menu_btn)

        font_btn = Gtk.MenuButton()
        font_btn.set_label("Aa")
        font_btn.set_tooltip_text("Change App Font Size (Ctrl++ / Ctrl+-)")
        font_btn.set_popover(self._build_font_popover())
        header.pack_end(font_btn)

        self._log_toggle_btn = Gtk.ToggleButton()
        self._log_toggle_btn.set_icon_name("utilities-terminal-symbolic")
        self._log_toggle_btn.set_tooltip_text("Operation Log (Ctrl+L)")
        self._log_toggle_btn.connect(
            "toggled",
            lambda btn: self._log_revealer.set_reveal_child(btn.get_active()),
        )
        header.pack_end(self._log_toggle_btn)

        toolbar.add_top_bar(header)

        root_vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)

        self._context_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self._context_bar.add_css_class("context-bar")
        self._context_bar.set_margin_start(12)
        self._context_bar.set_margin_end(12)
        self._context_bar.set_margin_top(6)
        self._context_bar.set_margin_bottom(6)
        self._context_bar.set_visible(False)

        self._context_label = Gtk.Label(label="")
        self._context_label.set_xalign(0.0)
        self._context_label.set_hexpand(True)
        self._context_primary_btn = Gtk.Button(label="")
        self._context_primary_btn.add_css_class("suggested-action")
        self._context_primary_btn.connect("clicked", self._on_context_primary_clicked)

        self._context_select_all_btn = Gtk.Button(label="Select All")
        self._context_select_all_btn.set_visible(False)
        self._context_select_all_btn.connect("clicked", self._on_toggle_select_all_updates)

        self._context_upgrade_selected_btn = Gtk.Button(label="Upgrade Selected")
        self._context_upgrade_selected_btn.add_css_class("suggested-action")
        self._context_upgrade_selected_btn.set_visible(False)
        self._context_upgrade_selected_btn.connect(
            "clicked", lambda _b: self._upgrade_selected_updates()
        )

        self._context_secondary_btn = Gtk.Button(label="Clear Queue")
        self._context_secondary_btn.set_visible(False)
        self._context_secondary_btn.connect("clicked", lambda _b: self._clear_queue())

        self._context_bar.append(self._context_label)
        self._context_bar.append(self._context_select_all_btn)
        self._context_bar.append(self._context_upgrade_selected_btn)
        self._context_bar.append(self._context_secondary_btn)
        self._context_bar.append(self._context_primary_btn)
        root_vbox.append(self._context_bar)

        paned = Gtk.Paned.new(Gtk.Orientation.HORIZONTAL)
        paned.set_vexpand(True)
        paned.set_shrink_start_child(False)
        paned.set_shrink_end_child(False)
        paned.set_position(490)

        paned.set_start_child(self._build_package_list_pane())
        paned.set_end_child(self._build_detail_pane())
        root_vbox.append(paned)

        root_vbox.append(self._build_log_drawer())

        toolbar.set_content(root_vbox)
        return toolbar

    def _build_maintenance_menu(self) -> Gio.Menu:
        menu = Gio.Menu()

        sec0 = Gio.Menu()
        sec0.append("Search & Install Packages…", "win.search-install")
        menu.append_section(None, sec0)

        sec1 = Gio.Menu()
        sec1.append("Sync Repositories (xbps-install -S)", "win.sync-repos")
        sec1.append("Remove Orphans (xbps-remove -o)", "win.remove-orphans")
        sec1.append("Clean Package Cache (xbps-remove -O)", "win.clean-cache")
        menu.append_section("Maintenance", sec1)

        sec2 = Gio.Menu()
        sec2.append("Verify Package DB (xbps-pkgdb -a)", "win.pkgdb-check")
        sec2.append("Reconfigure All Packages (xbps-reconfigure -a)", "win.reconfigure-all")
        sec2.append("View Active Repositories (xbps-query -L)", "win.view-repos")
        menu.append_section("System & Repositories", sec2)

        sec3 = Gio.Menu()
        sec3.append("Keyboard Shortcuts", "win.show-shortcuts")
        sec3.append("About VoidPkg", "win.show-about")
        menu.append_section(None, sec3)

        return menu

    def _build_package_list_pane(self) -> Gtk.Widget:
        vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        vbox.set_size_request(360, -1)

        # Count / filter status strip + Updates sort dropdown + quick switch to All Repos
        strip = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        strip.add_css_class("list-header-strip")
        strip.set_margin_start(12)
        strip.set_margin_end(12)
        strip.set_margin_top(6)
        strip.set_margin_bottom(6)

        self._list_status_lbl = Gtk.Label(label="Loading package catalog…")
        self._list_status_lbl.set_xalign(0.0)
        self._list_status_lbl.set_hexpand(True)
        self._list_status_lbl.add_css_class("dim-label")
        self._list_status_lbl.add_css_class("caption")

        self._updates_sort_dropdown = Gtk.DropDown.new_from_strings(
            [label for _, label in UPDATES_SORT_CHOICES]
        )
        self._updates_sort_dropdown.set_tooltip_text("Sort available updates")
        initial_idx = next(
            (i for i, (mode, _) in enumerate(UPDATES_SORT_CHOICES) if mode == self._updates_sort),
            0,
        )
        self._updates_sort_dropdown.set_selected(initial_idx)
        self._updates_sort_dropdown.connect(
            "notify::selected", self._on_updates_sort_changed
        )
        self._updates_sort_dropdown.set_visible(False)

        self._search_all_repos_btn = Gtk.Button(label="Search All Repos")
        self._search_all_repos_btn.add_css_class("flat")
        self._search_all_repos_btn.add_css_class("row-install-btn")
        self._search_all_repos_btn.set_visible(False)
        self._search_all_repos_btn.connect("clicked", self._on_switch_to_all_repos)

        strip.append(self._list_status_lbl)
        strip.append(self._updates_sort_dropdown)
        strip.append(self._search_all_repos_btn)
        vbox.append(strip)

        # Virtualized Gtk.ListView
        factory = Gtk.SignalListItemFactory()
        factory.connect("setup", self._on_row_setup)
        factory.connect("bind", self._on_row_bind)
        factory.connect("unbind", self._on_row_unbind)

        self._list_view = Gtk.ListView.new(self._selection_model, factory)
        self._list_view.add_css_class("package-list")

        scrolled = Gtk.ScrolledWindow()
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scrolled.set_vexpand(True)
        scrolled.set_child(self._list_view)
        vbox.append(scrolled)
        return vbox

    def _on_row_setup(
        self,
        _factory: Gtk.SignalListItemFactory,
        list_item: Gtk.ListItem,
    ) -> None:
        outer_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        outer_box.add_css_class("pkg-row")
        outer_box.set_margin_top(6)
        outer_box.set_margin_bottom(6)
        outer_box.set_margin_start(10)
        outer_box.set_margin_end(10)

        select_check = Gtk.CheckButton()
        select_check.set_valign(Gtk.Align.CENTER)
        select_check.set_tooltip_text("Select package for batch update")
        select_check.set_focusable(False)
        select_check.set_visible(False)
        select_check.connect(
            "toggled",
            lambda chk, ob=outer_box: self._on_update_check_toggled(ob, chk),
        )

        row_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        row_box.set_hexpand(True)

        top_line = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)

        name_lbl = Gtk.Label()
        name_lbl.set_xalign(0.0)
        name_lbl.set_ellipsize(Pango.EllipsizeMode.END)
        name_lbl.add_css_class("pkg-name")

        ver_lbl = Gtk.Label()
        ver_lbl.set_xalign(0.0)
        ver_lbl.set_hexpand(True)
        ver_lbl.set_ellipsize(Pango.EllipsizeMode.END)
        ver_lbl.add_css_class("pkg-version")
        ver_lbl.add_css_class("dim-label")
        ver_lbl.add_css_class("monospace")

        pill_lbl = Gtk.Label()
        pill_lbl.set_valign(Gtk.Align.CENTER)
        pill_lbl.add_css_class("status-pill")

        install_btn = Gtk.Button(label="Install")
        install_btn.set_valign(Gtk.Align.CENTER)
        install_btn.add_css_class("row-install-btn")
        install_btn.set_focusable(False)
        install_btn.connect(
            "clicked",
            lambda _b, rb=row_box: self._on_row_quick_install(rb._pkg_name),  # type: ignore[attr-defined]
        )

        upgrade_btn = Gtk.Button(label="Upgrade")
        upgrade_btn.set_valign(Gtk.Align.CENTER)
        upgrade_btn.add_css_class("suggested-action")
        upgrade_btn.add_css_class("row-install-btn")
        upgrade_btn.set_tooltip_text("Upgrade this package and its dependencies")
        upgrade_btn.set_focusable(False)
        upgrade_btn.connect(
            "clicked",
            lambda _b, rb=row_box: self._on_row_quick_upgrade(rb._pkg_name),  # type: ignore[attr-defined]
        )

        top_line.append(name_lbl)
        top_line.append(ver_lbl)
        top_line.append(pill_lbl)
        top_line.append(upgrade_btn)
        top_line.append(install_btn)

        desc_lbl = Gtk.Label()
        desc_lbl.set_xalign(0.0)
        desc_lbl.set_ellipsize(Pango.EllipsizeMode.END)
        desc_lbl.add_css_class("dim-label")
        desc_lbl.add_css_class("caption")

        row_box.append(top_line)
        row_box.append(desc_lbl)

        outer_box.append(select_check)
        outer_box.append(row_box)

        outer_box._pkg_name = ""  # type: ignore[attr-defined]
        outer_box._item = None  # type: ignore[attr-defined]
        outer_box._binding = False  # type: ignore[attr-defined]
        outer_box._select_check = select_check  # type: ignore[attr-defined]
        outer_box._name_lbl = name_lbl  # type: ignore[attr-defined]
        outer_box._ver_lbl = ver_lbl  # type: ignore[attr-defined]
        outer_box._pill_lbl = pill_lbl  # type: ignore[attr-defined]
        outer_box._install_btn = install_btn  # type: ignore[attr-defined]
        outer_box._upgrade_btn = upgrade_btn  # type: ignore[attr-defined]
        outer_box._desc_lbl = desc_lbl  # type: ignore[attr-defined]
        # Keep quick-action lambdas pointed at outer_box._pkg_name
        row_box._pkg_name = ""  # type: ignore[attr-defined]
        outer_box._inner_box = row_box  # type: ignore[attr-defined]
        list_item.set_child(outer_box)

    def _on_row_bind(
        self,
        _factory: Gtk.SignalListItemFactory,
        list_item: Gtk.ListItem,
    ) -> None:
        item: Optional[PackageItem] = list_item.get_item()
        row_box = list_item.get_child()
        if item is None or row_box is None:
            return
        row_box._item = item  # type: ignore[attr-defined]
        self._bound_rows.add(row_box)
        self._refresh_row_box(row_box, item)

    def _on_row_unbind(
        self,
        _factory: Gtk.SignalListItemFactory,
        list_item: Gtk.ListItem,
    ) -> None:
        row_box = list_item.get_child()
        if row_box is not None:
            row_box._item = None  # type: ignore[attr-defined]
            self._bound_rows.discard(row_box)

    def _refresh_row_box(self, row_box: Gtk.Box, item: PackageItem) -> None:
        row_box._binding = True  # type: ignore[attr-defined]
        row_box._pkg_name = item.name  # type: ignore[attr-defined]
        row_box._inner_box._pkg_name = item.name  # type: ignore[attr-defined]
        row_box._name_lbl.set_text(item.name)  # type: ignore[attr-defined]
        row_box._ver_lbl.set_text(item.version_display)  # type: ignore[attr-defined]
        row_box._desc_lbl.set_text(item.short_desc)  # type: ignore[attr-defined]

        check: Gtk.CheckButton = row_box._select_check  # type: ignore[attr-defined]
        show_check = self._active_view == FilterView.UPDATES and item.has_update
        check.set_visible(show_check)
        check.set_active(show_check and item.name in self._selected_updates)
        check.set_sensitive(not self._backend.is_busy)
        row_box._binding = False  # type: ignore[attr-defined]

        install_btn: Gtk.Button = row_box._install_btn  # type: ignore[attr-defined]
        install_btn.set_visible(not item.installed)
        install_btn.set_sensitive(not self._backend.is_busy)

        upgrade_btn: Gtk.Button = row_box._upgrade_btn  # type: ignore[attr-defined]
        upgrade_btn.set_visible(item.installed and item.has_update)
        upgrade_btn.set_sensitive(not self._backend.is_busy)

        pill: Gtk.Label = row_box._pill_lbl  # type: ignore[attr-defined]
        for cls in (
            "pill-installed",
            "pill-manual",
            "pill-update",
            "pill-held",
            "pill-orphan",
            "pill-queued",
        ):
            pill.remove_css_class(cls)

        status_text = item.status_label
        if status_text:
            pill.set_text(status_text)
            pill.set_visible(True)
            if item.is_queued:
                pill.add_css_class("pill-queued")
            elif item.has_update:
                pill.add_css_class("pill-update")
            elif item.held:
                pill.add_css_class("pill-held")
            elif item.orphan:
                pill.add_css_class("pill-orphan")
            elif item.manual:
                pill.add_css_class("pill-manual")
            elif item.installed:
                pill.add_css_class("pill-installed")
        else:
            pill.set_visible(False)

    def _refresh_all_visible_rows(self) -> None:
        for row_box in list(self._bound_rows):
            item = getattr(row_box, "_item", None)
            if item is not None:
                self._refresh_row_box(row_box, item)

    def _on_row_quick_install(self, pkg_name: str) -> None:
        if not pkg_name or self._backend.is_busy:
            return
        self._install_packages([pkg_name])

    def _on_row_quick_upgrade(self, pkg_name: str) -> None:
        if not pkg_name or self._backend.is_busy:
            return
        self._upgrade_packages([pkg_name])

    def _on_update_check_toggled(
        self,
        outer_box: Gtk.Box,
        check: Gtk.CheckButton,
    ) -> None:
        if getattr(outer_box, "_binding", False):
            return
        pkg_name = getattr(outer_box, "_pkg_name", "")
        if not pkg_name:
            return
        if check.get_active():
            self._selected_updates.add(pkg_name)
        else:
            self._selected_updates.discard(pkg_name)
        self._update_badges_and_context()

    def _visible_update_names(self) -> List[str]:
        if self._active_view != FilterView.UPDATES:
            return []
        names: List[str] = []
        n = self._sort_model.get_n_items()
        for i in range(n):
            item: PackageItem = self._sort_model.get_item(i)
            if item is not None and item.has_update:
                names.append(item.name)
        return names

    def _on_toggle_select_all_updates(self, _btn: Gtk.Button) -> None:
        visible = self._visible_update_names()
        if not visible:
            return
        if all(name in self._selected_updates for name in visible):
            for name in visible:
                self._selected_updates.discard(name)
                self._notify_item_updated(name)
        else:
            for name in visible:
                self._selected_updates.add(name)
                self._notify_item_updated(name)
        self._refresh_all_visible_rows()
        self._update_badges_and_context()

    def _upgrade_selected_updates(self) -> None:
        pkgs = sorted(
            name
            for name in self._selected_updates
            if name in self._items_by_name and self._items_by_name[name].has_update
        )
        if not pkgs or self._backend.is_busy:
            return
        self._upgrade_packages(pkgs)

    def _on_switch_to_all_repos(self, _btn: Gtk.Button) -> None:
        self._sidebar_list.select_row(self._sidebar_rows[FilterView.ALL])
        self._active_view = FilterView.ALL
        self._custom_filter.changed(Gtk.FilterChange.DIFFERENT)
        self._custom_sorter.changed(Gtk.SorterChange.DIFFERENT)
        self._refresh_all_visible_rows()
        self._update_badges_and_context()
        self._update_list_status_label()

    # ------------------------------------------------------------------
    # Detail Pane (Lazy Loaded)
    # ------------------------------------------------------------------

    def _build_detail_pane(self) -> Gtk.Widget:
        self._detail_stack = Gtk.Stack()
        self._detail_stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self._detail_stack.set_hexpand(True)

        empty = Adw.StatusPage()
        empty.set_icon_name("package-x-generic-symbolic")
        empty.set_title("No Package Selected")
        empty.set_description("Select a package from the list to inspect metadata, dependencies, and files.")
        self._detail_stack.add_named(empty, "empty")

        detail_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)

        header_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        header_box.set_margin_top(16)
        header_box.set_margin_bottom(12)
        header_box.set_margin_start(18)
        header_box.set_margin_end(18)

        title_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self._det_name_lbl = Gtk.Label()
        self._det_name_lbl.set_xalign(0.0)
        self._det_name_lbl.set_selectable(True)
        self._det_name_lbl.add_css_class("title-2")

        self._det_ver_lbl = Gtk.Label()
        self._det_ver_lbl.set_xalign(0.0)
        self._det_ver_lbl.set_selectable(True)
        self._det_ver_lbl.add_css_class("monospace")
        self._det_ver_lbl.add_css_class("dim-label")
        self._det_ver_lbl.set_valign(Gtk.Align.BASELINE)

        self._det_spinner = Gtk.Spinner()
        self._det_spinner.set_visible(False)

        title_row.append(self._det_name_lbl)
        title_row.append(self._det_ver_lbl)
        title_row.append(self._det_spinner)
        header_box.append(title_row)

        self._det_desc_lbl = Gtk.Label()
        self._det_desc_lbl.set_xalign(0.0)
        self._det_desc_lbl.set_wrap(True)
        self._det_desc_lbl.set_selectable(True)
        self._det_desc_lbl.add_css_class("dim-label")
        header_box.append(self._det_desc_lbl)

        self._det_pills_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        header_box.append(self._det_pills_box)

        action_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        action_bar.set_margin_top(4)

        self._btn_install = Gtk.Button(label="Install")
        self._btn_install.add_css_class("suggested-action")
        self._btn_install.connect("clicked", lambda _b: self._act_on_selected("install"))

        self._btn_upgrade = Gtk.Button(label="Upgrade")
        self._btn_upgrade.add_css_class("suggested-action")
        self._btn_upgrade.set_tooltip_text(
            "Upgrade this package and its dependencies (xbps-install -u)"
        )
        self._btn_upgrade.connect("clicked", lambda _b: self._act_on_selected("upgrade-pkg"))

        self._btn_remove = Gtk.Button(label="Remove")
        self._btn_remove.add_css_class("destructive-action")
        self._btn_remove.connect("clicked", lambda _b: self._act_on_selected("remove"))

        self._btn_remove_rec = Gtk.Button(label="Remove -R")
        self._btn_remove_rec.set_tooltip_text("Remove package and unused dependencies recursively")
        self._btn_remove_rec.connect("clicked", lambda _b: self._act_on_selected("remove-recursive"))

        self._btn_reinstall = Gtk.Button(label="Reinstall")
        self._btn_reinstall.connect("clicked", lambda _b: self._act_on_selected("reinstall"))

        self._btn_hold = Gtk.Button(label="Hold")
        self._btn_hold.connect("clicked", lambda _b: self._toggle_hold_selected())

        self._btn_queue = Gtk.ToggleButton(label="Add to Queue")
        self._btn_queue.connect("toggled", self._on_queue_button_toggled)

        for btn in (
            self._btn_install,
            self._btn_upgrade,
            self._btn_remove,
            self._btn_remove_rec,
            self._btn_reinstall,
            self._btn_hold,
            self._btn_queue,
        ):
            action_bar.append(btn)

        header_box.append(action_bar)
        detail_box.append(header_box)

        self._det_view_stack = Adw.ViewStack()
        switcher = Adw.ViewSwitcher()
        switcher.set_stack(self._det_view_stack)
        switcher.set_policy(Adw.ViewSwitcherPolicy.WIDE)
        switcher.set_margin_start(16)
        switcher.set_margin_end(16)
        switcher.set_margin_bottom(6)
        detail_box.append(switcher)

        self._det_view_stack.add_titled_with_icon(
            self._build_overview_tab(),
            "overview",
            "Overview",
            "dialog-information-symbolic",
        )
        self._det_view_stack.add_titled_with_icon(
            self._build_deps_tab(),
            "deps",
            "Dependencies",
            "network-workgroup-symbolic",
        )
        self._det_view_stack.add_titled_with_icon(
            self._build_files_tab(),
            "files",
            "Files",
            "folder-documents-symbolic",
        )
        self._det_view_stack.set_vexpand(True)
        detail_box.append(self._det_view_stack)

        self._detail_stack.add_named(detail_box, "detail")
        self._detail_stack.set_visible_child_name("empty")
        return self._detail_stack

    def _build_overview_tab(self) -> Gtk.Widget:
        scrolled = Gtk.ScrolledWindow()
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.set_margin_top(10)
        box.set_margin_bottom(16)
        box.set_margin_start(18)
        box.set_margin_end(18)

        self._overview_group = Adw.PreferencesGroup()
        self._overview_rows: Dict[str, Adw.ActionRow] = {}

        fields = [
            ("installed_size", "Installed Size"),
            ("filename_size", "Download Size"),
            ("architecture", "Architecture"),
            ("license", "License"),
            ("homepage", "Homepage"),
            ("install_date", "Install Date"),
            ("build_date", "Build Date"),
            ("repository", "Repository"),
            ("maintainer", "Maintainer"),
        ]
        for key, label in fields:
            row = Adw.ActionRow()
            row.set_title(label)
            row.set_subtitle("—")
            row.set_subtitle_selectable(True)
            row.add_css_class("property")
            if key == "homepage":
                self._homepage_btn = Gtk.LinkButton.new_with_label("", "Open")
                self._homepage_btn.set_valign(Gtk.Align.CENTER)
                self._homepage_btn.set_visible(False)
                row.add_suffix(self._homepage_btn)
            self._overview_rows[key] = row
            self._overview_group.add(row)

        box.append(self._overview_group)
        scrolled.set_child(box)
        return scrolled

    def _build_deps_tab(self) -> Gtk.Widget:
        scrolled = Gtk.ScrolledWindow()
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        box.set_margin_top(10)
        box.set_margin_bottom(16)
        box.set_margin_start(18)
        box.set_margin_end(18)

        self._deps_heading = Gtk.Label(label="Runtime Dependencies (0)")
        self._deps_heading.set_xalign(0.0)
        self._deps_heading.add_css_class("heading")
        box.append(self._deps_heading)

        self._deps_flow = Gtk.FlowBox()
        self._deps_flow.set_selection_mode(Gtk.SelectionMode.NONE)
        self._deps_flow.set_row_spacing(6)
        self._deps_flow.set_column_spacing(6)
        self._deps_flow.set_max_children_per_line(6)
        box.append(self._deps_flow)

        self._rdeps_heading = Gtk.Label(label="Required By (0)")
        self._rdeps_heading.set_xalign(0.0)
        self._rdeps_heading.add_css_class("heading")
        self._rdeps_heading.set_margin_top(8)
        box.append(self._rdeps_heading)

        self._rdeps_flow = Gtk.FlowBox()
        self._rdeps_flow.set_selection_mode(Gtk.SelectionMode.NONE)
        self._rdeps_flow.set_row_spacing(6)
        self._rdeps_flow.set_column_spacing(6)
        self._rdeps_flow.set_max_children_per_line(6)
        box.append(self._rdeps_flow)

        scrolled.set_child(box)
        return scrolled

    def _build_files_tab(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_margin_top(10)
        box.set_margin_bottom(12)
        box.set_margin_start(16)
        box.set_margin_end(16)

        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self._files_search = Gtk.SearchEntry()
        self._files_search.set_placeholder_text("Filter installed files…")
        self._files_search.set_hexpand(True)
        self._files_search.connect("search-changed", self._on_files_filter_changed)

        self._files_count_lbl = Gtk.Label(label="0 files")
        self._files_count_lbl.add_css_class("dim-label")
        self._files_count_lbl.add_css_class("caption")

        top.append(self._files_search)
        top.append(self._files_count_lbl)
        box.append(top)

        self._files_filter = Gtk.CustomFilter.new(self._filter_file_item)
        self._files_filter_model = Gtk.FilterListModel.new(
            self._files_model, self._files_filter
        )
        files_selection = Gtk.NoSelection.new(self._files_filter_model)

        file_factory = Gtk.SignalListItemFactory()
        file_factory.connect("setup", self._on_file_row_setup)
        file_factory.connect("bind", self._on_file_row_bind)

        files_list = Gtk.ListView.new(files_selection, file_factory)
        files_list.add_css_class("files-list")

        scrolled = Gtk.ScrolledWindow()
        scrolled.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        scrolled.set_vexpand(True)
        scrolled.add_css_class("frame")
        scrolled.set_child(files_list)
        box.append(scrolled)

        return box

    def _on_file_row_setup(
        self,
        _factory: Gtk.SignalListItemFactory,
        list_item: Gtk.ListItem,
    ) -> None:
        lbl = Gtk.Label()
        lbl.set_xalign(0.0)
        lbl.set_selectable(True)
        lbl.add_css_class("monospace")
        lbl.add_css_class("caption")
        lbl.set_margin_top(2)
        lbl.set_margin_bottom(2)
        lbl.set_margin_start(8)
        lbl.set_margin_end(8)
        list_item.set_child(lbl)

    def _on_file_row_bind(
        self,
        _factory: Gtk.SignalListItemFactory,
        list_item: Gtk.ListItem,
    ) -> None:
        item = list_item.get_item()
        lbl = list_item.get_child()
        if item is not None and lbl is not None:
            lbl.set_text(item.get_string())

    def _filter_file_item(self, item: Gtk.StringObject) -> bool:
        if not self._files_filter_text:
            return True
        return self._files_filter_text in item.get_string().lower()

    def _on_files_filter_changed(self, entry: Gtk.SearchEntry) -> None:
        self._files_filter_text = entry.get_text().strip().lower()
        self._files_filter.changed(Gtk.FilterChange.DIFFERENT)
        self._files_count_lbl.set_text(
            f"{self._files_filter_model.get_n_items():,} files"
        )

    # ------------------------------------------------------------------
    # Collapsible Operation Log / Output Drawer
    # ------------------------------------------------------------------

    def _build_log_drawer(self) -> Gtk.Widget:
        self._log_revealer = Gtk.Revealer()
        self._log_revealer.set_transition_type(Gtk.RevealerTransitionType.SLIDE_UP)
        self._log_revealer.set_reveal_child(False)

        drawer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        drawer.add_css_class("log-drawer")
        drawer.set_size_request(-1, 220)

        bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        bar.set_margin_top(6)
        bar.set_margin_bottom(6)
        bar.set_margin_start(12)
        bar.set_margin_end(12)

        self._log_spinner = Gtk.Spinner()
        self._log_spinner.set_visible(False)

        self._log_status_lbl = Gtk.Label(label="Operation Log")
        self._log_status_lbl.set_xalign(0.0)
        self._log_status_lbl.set_hexpand(True)
        self._log_status_lbl.add_css_class("heading")

        self._log_cancel_btn = Gtk.Button(label="Cancel")
        self._log_cancel_btn.add_css_class("destructive-action")
        self._log_cancel_btn.set_sensitive(False)
        self._log_cancel_btn.connect("clicked", self._on_cancel_operation)

        clear_btn = Gtk.Button(label="Clear")
        clear_btn.connect("clicked", lambda _b: self._log_buffer.set_text(""))

        close_btn = Gtk.Button.new_from_icon_name("window-close-symbolic")
        close_btn.add_css_class("flat")
        close_btn.connect("clicked", lambda _b: self._set_log_drawer_open(False))

        bar.append(self._log_spinner)
        bar.append(self._log_status_lbl)
        bar.append(self._log_cancel_btn)
        bar.append(clear_btn)
        bar.append(close_btn)
        drawer.append(bar)

        self._log_view = Gtk.TextView()
        self._log_view.set_editable(False)
        self._log_view.set_cursor_visible(False)
        self._log_view.set_monospace(True)
        self._log_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self._log_view.set_left_margin(12)
        self._log_view.set_right_margin(12)
        self._log_view.set_top_margin(6)
        self._log_view.set_bottom_margin(8)
        self._log_buffer = self._log_view.get_buffer()

        scrolled = Gtk.ScrolledWindow()
        scrolled.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        scrolled.set_vexpand(True)
        scrolled.set_child(self._log_view)
        drawer.append(scrolled)

        self._log_revealer.set_child(drawer)
        return self._log_revealer

    def _set_log_drawer_open(self, opened: bool) -> None:
        self._log_revealer.set_reveal_child(opened)
        if self._log_toggle_btn.get_active() != opened:
            self._log_toggle_btn.set_active(opened)

    def _toggle_log_drawer(self) -> None:
        self._set_log_drawer_open(not self._log_revealer.get_reveal_child())

    def _append_log(self, text: str) -> None:
        end_iter = self._log_buffer.get_end_iter()
        self._log_buffer.insert(end_iter, text)
        mark = self._log_buffer.get_insert()
        self._log_view.scroll_mark_onscreen(mark)

    # ------------------------------------------------------------------
    # Catalog Loading, Filtering & Sorting
    # ------------------------------------------------------------------

    def refresh_catalog(self) -> bool:
        self._loading_spinner.set_visible(True)
        self._loading_spinner.start()
        self._refresh_btn.set_sensitive(False)
        self._list_status_lbl.set_text("Refreshing XBPS package catalog…")

        self._backend.load_catalog_async(
            lambda snap: GLib.idle_add(self._on_catalog_loaded, snap)
        )
        return False

    def _on_catalog_loaded(self, snapshot: CatalogSnapshot) -> bool:
        self._loading_spinner.stop()
        self._loading_spinner.set_visible(False)
        self._refresh_btn.set_sensitive(True)

        self._installed_versions = snapshot.installed_versions

        new_items: List[PackageItem] = []
        new_by_name: Dict[str, PackageItem] = {}
        new_index: Dict[str, int] = {}

        valid_queue: Dict[str, QueueAction] = {}

        for idx, rec in enumerate(snapshot.packages):
            name = rec["name"]
            q_act = self._queue.get(name, QueueAction.NONE)
            if q_act != QueueAction.NONE:
                if q_act == QueueAction.INSTALL and rec["installed"]:
                    q_act = QueueAction.NONE
                elif q_act == QueueAction.UPGRADE and not rec["update_version"]:
                    q_act = QueueAction.NONE
                elif q_act in (QueueAction.REMOVE, QueueAction.REMOVE_RECURSIVE) and not rec["installed"]:
                    q_act = QueueAction.NONE
                else:
                    valid_queue[name] = q_act

            item = PackageItem(
                name=name,
                version=rec["version"],
                short_desc=rec["short_desc"],
                installed=rec["installed"],
                manual=rec["manual"],
                orphan=rec["orphan"],
                held=rec["held"],
                update_version=rec["update_version"],
                queued_action=q_act.value,
            )
            new_items.append(item)
            new_by_name[name] = item
            new_index[name] = idx

        self._queue = valid_queue
        update_name_set = set(snapshot.update_names)
        self._selected_updates = {
            n for n in self._selected_updates if n in update_name_set
        }
        self._items_by_name = new_by_name
        self._index_by_name = new_index

        old_n = self._store.get_n_items()
        self._store.splice(0, old_n, new_items)

        self._counts = {
            FilterView.ALL.value: snapshot.counts.get("all", 0),
            FilterView.INSTALLED.value: snapshot.counts.get("installed", 0),
            FilterView.MANUAL.value: snapshot.counts.get("manual", 0),
            FilterView.UPDATES.value: snapshot.counts.get("updates", 0),
            FilterView.ORPHANS.value: snapshot.counts.get("orphans", 0),
            FilterView.HELD.value: snapshot.counts.get("held", 0),
            FilterView.QUEUE.value: len(self._queue),
        }
        self._update_badges_and_context()
        self._custom_filter.changed(Gtk.FilterChange.DIFFERENT)
        self._custom_sorter.changed(Gtk.SorterChange.DIFFERENT)
        self._update_list_status_label()

        # Fetch build dates for upgradable packages in the background without blocking startup
        if snapshot.update_names:
            self._dates_request_seq += 1
            req_id = self._dates_request_seq
            self._backend.fetch_update_dates_async(
                snapshot.update_names,
                lambda dates, rid=req_id: GLib.idle_add(
                    self._on_update_dates_loaded, dates, rid
                ),
            )

        if snapshot.errors:
            self._append_log("[VoidPkg Warning] " + " | ".join(snapshot.errors) + "\n")
            self._show_toast("Loaded with warnings — check Operation Log")

        if self._selected_name and self._selected_name in self._items_by_name:
            self._load_details_for(self._items_by_name[self._selected_name])

        return False

    def _on_update_dates_loaded(
        self,
        dates: Dict[str, Tuple[str, int]],
        req_id: int,
    ) -> bool:
        if req_id != self._dates_request_seq or not dates:
            return False

        for name, (short_date, ts) in dates.items():
            item = self._items_by_name.get(name)
            if item is not None:
                item.update_date = short_date
                item.update_timestamp = ts
                self._notify_item_updated(name)

        if self._active_view == FilterView.UPDATES:
            self._custom_sorter.changed(Gtk.SorterChange.DIFFERENT)
        self._refresh_all_visible_rows()

        if self._selected_name and self._selected_name in dates:
            sel = self._items_by_name.get(self._selected_name)
            if sel is not None:
                self._det_ver_lbl.set_text(sel.version_display)

        return False

    def _filter_func(self, item: PackageItem) -> bool:
        view = self._active_view
        if view == FilterView.INSTALLED and not item.installed:
            return False
        if view == FilterView.MANUAL and not item.manual:
            return False
        if view == FilterView.UPDATES and not item.has_update:
            return False
        if view == FilterView.ORPHANS and not item.orphan:
            return False
        if view == FilterView.HELD and not item.held:
            return False
        if view == FilterView.QUEUE and not item.is_queued:
            return False

        if self._search_text:
            q = self._search_text
            if q not in item.name_lower and q not in item.desc_lower:
                return False
        return True

    def _sort_func(
        self,
        a: PackageItem,
        b: PackageItem,
        _user_data: object = None,
    ) -> int:
        if self._active_view == FilterView.UPDATES:
            if self._updates_sort == UpdateSortOrder.LATEST:
                if a.update_timestamp != b.update_timestamp:
                    return (
                        Gtk.Ordering.SMALLER
                        if a.update_timestamp > b.update_timestamp
                        else Gtk.Ordering.LARGER
                    )
            elif self._updates_sort == UpdateSortOrder.OLDEST:
                # Known dates first (oldest -> newest), unknown (0) last
                ta = a.update_timestamp if a.update_timestamp > 0 else 10**18
                tb = b.update_timestamp if b.update_timestamp > 0 else 10**18
                if ta != tb:
                    return Gtk.Ordering.SMALLER if ta < tb else Gtk.Ordering.LARGER

        if a.name_lower < b.name_lower:
            return Gtk.Ordering.SMALLER
        if a.name_lower > b.name_lower:
            return Gtk.Ordering.LARGER
        return Gtk.Ordering.EQUAL

    def _on_updates_sort_changed(
        self,
        dropdown: Gtk.DropDown,
        _pspec: object,
    ) -> None:
        idx = dropdown.get_selected()
        if 0 <= idx < len(UPDATES_SORT_CHOICES):
            mode = UPDATES_SORT_CHOICES[idx][0]
            self._updates_sort = mode
            app = self.get_application()
            if app is not None and hasattr(app, "set_updates_sort"):
                app.set_updates_sort(mode.value)
            self._custom_sorter.changed(Gtk.SorterChange.DIFFERENT)

    def _on_sidebar_row_selected(
        self,
        _listbox: Gtk.ListBox,
        row: Optional[Gtk.ListBoxRow],
    ) -> None:
        if row is None:
            return
        self._active_view = row._filter_view  # type: ignore[attr-defined]
        self._custom_filter.changed(Gtk.FilterChange.DIFFERENT)
        self._custom_sorter.changed(Gtk.SorterChange.DIFFERENT)
        self._refresh_all_visible_rows()
        self._update_badges_and_context()
        self._update_list_status_label()

    def _on_search_changed(self, entry: Gtk.SearchEntry) -> None:
        if self._search_debounce_id:
            GLib.source_remove(self._search_debounce_id)
            self._search_debounce_id = 0
        text = entry.get_text().strip().lower()
        self._search_debounce_id = GLib.timeout_add(120, self._apply_search_filter, text)

    def _apply_search_filter(self, text: str) -> bool:
        self._search_debounce_id = 0
        self._search_text = text
        self._custom_filter.changed(Gtk.FilterChange.DIFFERENT)
        self._update_list_status_label()
        return False

    def _update_list_status_label(self) -> None:
        visible = self._filter_model.get_n_items()
        total = self._store.get_n_items()
        if self._search_text:
            self._list_status_lbl.set_text(
                f"Showing {visible:,} matching packages (out of {total:,})"
            )
            self._search_all_repos_btn.set_visible(self._active_view != FilterView.ALL)
        else:
            self._list_status_lbl.set_text(f"{visible:,} packages")
            self._search_all_repos_btn.set_visible(False)

        self._updates_sort_dropdown.set_visible(self._active_view == FilterView.UPDATES)

    def _update_badges_and_context(self) -> None:
        self._counts[FilterView.QUEUE.value] = len(self._queue)
        for view, badge in self._sidebar_badges.items():
            cnt = self._counts.get(view.value, 0)
            badge.set_text(f"{cnt:,}")
            badge.set_visible(cnt > 0 or view == FilterView.ALL)

        updates_cnt = self._counts.get(FilterView.UPDATES.value, 0)
        orphans_cnt = self._counts.get(FilterView.ORPHANS.value, 0)
        queue_cnt = len(self._queue)

        self._sidebar_upgrade_btn.set_visible(updates_cnt > 0)
        self._sidebar_upgrade_btn.set_label(f"Upgrade System ({updates_cnt})")

        self._sidebar_apply_queue_btn.set_visible(queue_cnt > 0)
        self._sidebar_apply_queue_btn.set_label(f"Apply Queue ({queue_cnt})")

        self._context_secondary_btn.set_visible(False)
        self._context_select_all_btn.set_visible(False)
        self._context_upgrade_selected_btn.set_visible(False)
        self._context_primary_btn.add_css_class("suggested-action")

        if self._active_view == FilterView.UPDATES and updates_cnt > 0:
            sel_cnt = len(self._selected_updates)
            visible_updates = self._visible_update_names()
            all_vis_selected = bool(visible_updates) and all(
                n in self._selected_updates for n in visible_updates
            )
            self._context_select_all_btn.set_label(
                "Clear Selection" if all_vis_selected else "Select All"
            )
            self._context_select_all_btn.set_visible(True)

            if sel_cnt > 0:
                self._context_label.set_text(
                    f"{sel_cnt} of {updates_cnt} update(s) selected."
                )
                self._context_upgrade_selected_btn.set_label(
                    f"Upgrade Selected ({sel_cnt})"
                )
                self._context_upgrade_selected_btn.set_visible(True)
                self._context_primary_btn.set_label("Upgrade All")
                self._context_primary_btn.remove_css_class("suggested-action")
            else:
                self._context_label.set_text(
                    f"{updates_cnt} package update(s) available."
                )
                self._context_primary_btn.set_label("Upgrade System")
            self._context_bar.set_visible(True)
        elif self._active_view == FilterView.ORPHANS and orphans_cnt > 0:
            self._context_label.set_text(
                f"{orphans_cnt} unused auto-installed orphan package(s)."
            )
            self._context_primary_btn.set_label("Remove Orphans")
            self._context_bar.set_visible(True)
        elif self._active_view == FilterView.QUEUE and queue_cnt > 0:
            self._context_label.set_text(
                f"{queue_cnt} staged package action(s) ready to apply."
            )
            self._context_primary_btn.set_label("Apply Queue")
            self._context_secondary_btn.set_visible(True)
            self._context_bar.set_visible(True)
        else:
            self._context_bar.set_visible(False)

    def _on_context_primary_clicked(self, _btn: Gtk.Button) -> None:
        if self._active_view == FilterView.UPDATES:
            self._start_system_upgrade()
        elif self._active_view == FilterView.ORPHANS:
            self._start_clean_orphans()
        elif self._active_view == FilterView.QUEUE:
            self._apply_queue()

    # ------------------------------------------------------------------
    # Search & Install Dialog
    # ------------------------------------------------------------------

    def _open_search_install_dialog(self) -> None:
        if self._backend.is_busy:
            self._show_toast("Wait for the active operation to finish.")
            return
        show_search_install_dialog(
            parent=self,
            catalog_by_name=self._items_by_name,
            backend=self._backend,
            on_install_packages=self._install_packages,
            initial_query=self._search_entry.get_text(),
        )

    def _install_packages(self, pkgs: List[str]) -> None:
        if not pkgs or self._backend.is_busy:
            return
        if len(pkgs) == 1:
            title = f"Install {pkgs[0]}?"
        else:
            title = f"Install {len(pkgs)} Packages?"
        self._run_dry_run_then_execute(
            title=title,
            steps=[("install", pkgs)],
            clear_queue_on_success=False,
        )

    def _upgrade_packages(self, pkgs: List[str]) -> None:
        if not pkgs or self._backend.is_busy:
            return
        if len(pkgs) == 1:
            title = f"Upgrade {pkgs[0]} and Dependencies?"
        else:
            title = f"Upgrade {len(pkgs)} Packages and Dependencies?"
        self._run_dry_run_then_execute(
            title=title,
            steps=[("upgrade-pkg", pkgs)],
            clear_queue_on_success=False,
        )

    # ------------------------------------------------------------------
    # Selection & Lazy Detail Loading
    # ------------------------------------------------------------------

    def _on_selection_changed(self, selection: Gtk.SingleSelection, _pspec: object) -> None:
        item: Optional[PackageItem] = selection.get_selected_item()
        if item is None:
            self._selected_name = None
            self._detail_stack.set_visible_child_name("empty")
            return
        self._load_details_for(item)

    def _load_details_for(self, item: PackageItem) -> None:
        self._selected_name = item.name
        self._detail_stack.set_visible_child_name("detail")

        self._det_name_lbl.set_text(item.name)
        self._det_ver_lbl.set_text(item.version_display)
        self._det_desc_lbl.set_text(item.short_desc or "No description available.")

        self._render_detail_pills(item)
        self._update_detail_action_buttons(item)

        self._det_spinner.set_visible(True)
        self._det_spinner.start()
        for row in self._overview_rows.values():
            row.set_subtitle("Loading…")
        self._homepage_btn.set_visible(False)

        self._detail_request_seq += 1
        req_id = self._detail_request_seq

        self._backend.fetch_details_async(
            item.name,
            item.installed,
            lambda bundle, rid=req_id: GLib.idle_add(self._on_details_loaded, bundle, rid),
        )

    def _render_detail_pills(self, item: PackageItem) -> None:
        while (child := self._det_pills_box.get_first_child()) is not None:
            self._det_pills_box.remove(child)

        pills: List[Tuple[str, str]] = []
        if item.installed:
            pills.append(("Installed", "pill-installed"))
            pills.append(("Manual" if item.manual else "Auto", "pill-manual"))
        else:
            pills.append(("Not Installed", "pill-neutral"))

        if item.has_update:
            pills.append((f"Update: {item.update_version}", "pill-update"))
        if item.held:
            pills.append(("Held", "pill-held"))
        if item.orphan:
            pills.append(("Orphan", "pill-orphan"))
        if item.is_queued:
            pills.append((item.status_label, "pill-queued"))

        for text, css in pills:
            lbl = Gtk.Label(label=text)
            lbl.add_css_class("status-pill")
            lbl.add_css_class(css)
            self._det_pills_box.append(lbl)

    def _update_detail_action_buttons(self, item: PackageItem) -> None:
        busy = self._backend.is_busy
        self._btn_install.set_visible(not item.installed)
        self._btn_install.set_sensitive(not busy)

        self._btn_upgrade.set_visible(item.installed and item.has_update)
        self._btn_upgrade.set_sensitive(not busy)

        self._btn_remove.set_visible(item.installed)
        self._btn_remove.set_sensitive(not busy)

        self._btn_remove_rec.set_visible(item.installed)
        self._btn_remove_rec.set_sensitive(not busy)

        self._btn_reinstall.set_visible(item.installed)
        self._btn_reinstall.set_sensitive(not busy)

        self._btn_hold.set_visible(item.installed)
        self._btn_hold.set_label("Unhold" if item.held else "Hold")
        self._btn_hold.set_sensitive(not busy)

        self._btn_queue.handler_block_by_func(self._on_queue_button_toggled)
        self._btn_queue.set_active(item.is_queued)
        self._btn_queue.set_label("In Queue" if item.is_queued else "Add to Queue")
        self._btn_queue.handler_unblock_by_func(self._on_queue_button_toggled)

    def _on_details_loaded(self, bundle: LazyDetailBundle, req_id: int) -> bool:
        if req_id != self._detail_request_seq:
            return False

        self._det_spinner.stop()
        self._det_spinner.set_visible(False)

        d = bundle.details
        if d.short_desc:
            self._det_desc_lbl.set_text(d.short_desc)

        values = {
            "installed_size": d.installed_size or "—",
            "filename_size": d.filename_size or "—",
            "architecture": d.architecture or "—",
            "license": d.license or "—",
            "homepage": d.homepage or "—",
            "install_date": d.install_date or "Not installed",
            "build_date": d.build_date or "—",
            "repository": d.repository or "Local / Installed",
            "maintainer": d.maintainer or "—",
        }
        for key, val in values.items():
            self._overview_rows[key].set_subtitle(val)

        if d.homepage and d.homepage.startswith(("http://", "https://")):
            self._homepage_btn.set_uri(d.homepage)
            self._homepage_btn.set_visible(True)
        else:
            self._homepage_btn.set_visible(False)

        self._populate_dep_flow(self._deps_flow, bundle.dependencies)
        self._deps_heading.set_text(f"Runtime Dependencies ({len(bundle.dependencies)})")

        self._populate_dep_flow(self._rdeps_flow, bundle.reverse_dependencies)
        self._rdeps_heading.set_text(f"Required By ({len(bundle.reverse_dependencies)})")

        old_n = self._files_model.get_n_items()
        if bundle.files:
            self._files_model.splice(0, old_n, bundle.files)
        else:
            item = self._items_by_name.get(bundle.name)
            placeholder = (
                ["(No files recorded)"]
                if (item and item.installed)
                else ["(Install package to view installed files)"]
            )
            self._files_model.splice(0, old_n, placeholder)

        self._files_search.set_text("")
        self._files_filter_text = ""
        self._files_filter.changed(Gtk.FilterChange.DIFFERENT)
        self._files_count_lbl.set_text(f"{len(bundle.files):,} files")
        return False

    def _populate_dep_flow(
        self,
        flow: Gtk.FlowBox,
        deps: List[Tuple[str, str]],
    ) -> None:
        while (child := flow.get_first_child()) is not None:
            flow.remove(child)

        if not deps:
            lbl = Gtk.Label(label="None")
            lbl.add_css_class("dim-label")
            flow.append(lbl)
            return

        for pkg_name, raw_spec in deps:
            btn = Gtk.Button(label=raw_spec)
            btn.add_css_class("pill-button")
            btn.add_css_class("monospace")
            btn.set_tooltip_text(f"Jump to {pkg_name}")
            btn.connect("clicked", lambda _b, target=pkg_name: self._jump_to_package(target))
            flow.append(btn)

    def _jump_to_package(self, pkg_name: str) -> None:
        if pkg_name not in self._items_by_name:
            self._show_toast(f"Package '{pkg_name}' is not in the current catalog.")
            return

        self._search_entry.set_text("")
        self._search_text = ""
        self._sidebar_list.select_row(self._sidebar_rows[FilterView.ALL])
        self._active_view = FilterView.ALL
        self._custom_filter.changed(Gtk.FilterChange.DIFFERENT)
        self._custom_sorter.changed(Gtk.SorterChange.DIFFERENT)

        n_items = self._selection_model.get_n_items()
        for pos in range(n_items):
            item: PackageItem = self._selection_model.get_item(pos)
            if item.name == pkg_name:
                self._selection_model.set_selected(pos)
                self._list_view.scroll_to(pos, Gtk.ListScrollFlags.FOCUS, None)
                return

    # ------------------------------------------------------------------
    # Queue Management
    # ------------------------------------------------------------------

    def _on_queue_button_toggled(self, btn: Gtk.ToggleButton) -> None:
        if not self._selected_name:
            return
        item = self._items_by_name.get(self._selected_name)
        if item is None:
            return

        if btn.get_active():
            if not item.installed:
                action = QueueAction.INSTALL
                label = "install"
            elif item.has_update:
                action = QueueAction.UPGRADE
                label = "upgrade"
            else:
                action = QueueAction.REMOVE
                label = "remove"
            self._queue[item.name] = action
            item.queued_action = action.value
            self._show_toast(f"Queued {item.name} for {label}.")
        else:
            self._queue.pop(item.name, None)
            item.queued_action = ""
            self._show_toast(f"Removed {item.name} from queue.")

        self._notify_item_updated(item.name)
        self._render_detail_pills(item)
        self._update_detail_action_buttons(item)
        self._update_badges_and_context()

    def _clear_queue(self) -> None:
        names = list(self._queue.keys())
        self._queue.clear()
        for name in names:
            item = self._items_by_name.get(name)
            if item is not None:
                item.queued_action = ""
                self._notify_item_updated(name)
        if self._selected_name and self._selected_name in self._items_by_name:
            sel = self._items_by_name[self._selected_name]
            self._render_detail_pills(sel)
            self._update_detail_action_buttons(sel)
        self._update_badges_and_context()
        self._custom_filter.changed(Gtk.FilterChange.DIFFERENT)
        self._show_toast("Queue cleared.")

    def _notify_item_updated(self, name: str) -> None:
        idx = self._index_by_name.get(name)
        if idx is not None:
            self._store.items_changed(idx, 1, 1)

    def _build_queue_steps(self) -> List[Tuple[str, List[str]]]:
        grouped: Dict[str, List[str]] = {}
        for name, action in self._queue.items():
            grouped.setdefault(action.value, []).append(name)

        order = [
            QueueAction.UPGRADE.value,
            QueueAction.INSTALL.value,
            QueueAction.REINSTALL.value,
            QueueAction.REMOVE.value,
            QueueAction.REMOVE_RECURSIVE.value,
        ]
        steps: List[Tuple[str, List[str]]] = []
        for act in order:
            pkgs = sorted(grouped.get(act, []))
            if pkgs:
                steps.append((act, pkgs))
        return steps

    def _apply_queue(self) -> None:
        if not self._queue:
            return
        steps = self._build_queue_steps()
        self._run_dry_run_then_execute(
            title="Apply Queued Changes?",
            steps=steps,
            clear_queue_on_success=True,
        )

    # ------------------------------------------------------------------
    # Direct Package & System Transactions (Dry-Run First!)
    # ------------------------------------------------------------------

    def _act_on_selected(self, subcmd: str) -> None:
        if not self._selected_name or self._backend.is_busy:
            return
        pkg = self._selected_name
        titles = {
            "install": f"Install {pkg}?",
            "upgrade-pkg": f"Upgrade {pkg} and Dependencies?",
            "reinstall": f"Reinstall {pkg}?",
            "remove": f"Remove {pkg}?",
            "remove-recursive": f"Remove {pkg} Recursively?",
        }
        self._run_dry_run_then_execute(
            title=titles.get(subcmd, f"Apply {subcmd} to {pkg}?"),
            steps=[(subcmd, [pkg])],
            clear_queue_on_success=False,
        )

    def _toggle_hold_selected(self) -> None:
        if not self._selected_name or self._backend.is_busy:
            return
        item = self._items_by_name.get(self._selected_name)
        if item is None:
            return
        subcmd = "unhold" if item.held else "hold"
        self._execute_privileged([(subcmd, [item.name])], clear_queue_on_success=False)

    def _start_system_upgrade(self) -> None:
        if self._backend.is_busy:
            return
        self._run_dry_run_then_execute(
            title="Upgrade System?",
            steps=[("upgrade", [])],
            clear_queue_on_success=False,
        )

    def _start_clean_orphans(self) -> None:
        if self._backend.is_busy:
            return
        self._run_dry_run_then_execute(
            title="Remove Orphan Packages?",
            steps=[("clean-orphans", [])],
            clear_queue_on_success=False,
        )

    def _run_dry_run_then_execute(
        self,
        title: str,
        steps: List[Tuple[str, List[str]]],
        clear_queue_on_success: bool,
    ) -> None:
        self._loading_spinner.set_visible(True)
        self._loading_spinner.start()

        def _on_dry_run_done(summary: DryRunSummary, err: str) -> bool:
            self._loading_spinner.stop()
            self._loading_spinner.set_visible(False)

            if err and summary.is_empty:
                self._set_log_drawer_open(True)
                self._append_log(f"[Dry-Run Error]\n{err}\n")
                self._show_toast("Dry-run failed — see Operation Log.")
                return False

            if summary.is_empty:
                self._show_toast("Nothing to do — system is already in the requested state.")
                return False

            show_dry_run_dialog(
                parent=self,
                title=title,
                summary=summary,
                on_confirm=lambda: self._execute_privileged(
                    steps, clear_queue_on_success=clear_queue_on_success
                ),
            )
            return False

        self._backend.dry_run_steps_async(
            steps,
            self._installed_versions,
            lambda summary, err: GLib.idle_add(_on_dry_run_done, summary, err),
        )

    def _execute_privileged(
        self,
        steps: List[Tuple[str, List[str]]],
        clear_queue_on_success: bool,
    ) -> None:
        if self._backend.is_busy:
            self._show_toast("Another operation is currently running.")
            return

        self._set_log_drawer_open(True)
        self._log_spinner.set_visible(True)
        self._log_spinner.start()
        self._log_status_lbl.set_text("Running privileged XBPS operation…")
        self._log_cancel_btn.set_sensitive(True)
        self._set_action_buttons_sensitive(False)

        def _on_line(line: str) -> bool:
            self._append_log(line)
            return False

        def _on_done(rc: int, cancelled: bool) -> bool:
            self._log_spinner.stop()
            self._log_spinner.set_visible(False)
            self._log_cancel_btn.set_sensitive(False)
            self._set_action_buttons_sensitive(True)

            if cancelled:
                self._log_status_lbl.set_text("Operation cancelled")
                self._show_toast("Operation cancelled.")
            elif rc == 0:
                self._log_status_lbl.set_text("Operation completed successfully")
                self._show_toast("Operation completed.")
                if clear_queue_on_success:
                    self._queue.clear()
            else:
                self._log_status_lbl.set_text(f"Operation failed (exit code {rc})")
                self._show_toast(f"Operation failed (exit code {rc}).")

            self.refresh_catalog()
            return False

        self._backend.run_privileged_steps_async(
            steps,
            on_line=lambda line: GLib.idle_add(_on_line, line),
            on_complete=lambda rc, cancelled: GLib.idle_add(_on_done, rc, cancelled),
        )

    def _on_cancel_operation(self, _btn: Gtk.Button) -> None:
        if self._backend.cancel_active_operation():
            self._log_status_lbl.set_text("Cancelling…")
            self._log_cancel_btn.set_sensitive(False)

    def _set_action_buttons_sensitive(self, sensitive: bool) -> None:
        for btn in (
            self._btn_install,
            self._btn_upgrade,
            self._btn_remove,
            self._btn_remove_rec,
            self._btn_reinstall,
            self._btn_hold,
            self._search_install_btn,
            self._sidebar_upgrade_btn,
            self._sidebar_apply_queue_btn,
            self._context_primary_btn,
            self._context_upgrade_selected_btn,
            self._context_select_all_btn,
        ):
            btn.set_sensitive(sensitive)
        self._refresh_all_visible_rows()

    # ------------------------------------------------------------------
    # Maintenance Menu Handlers
    # ------------------------------------------------------------------

    def _on_action_search_install(self, _act: Gio.SimpleAction, _param: object) -> None:
        self._open_search_install_dialog()

    def _on_action_sync_repos(self, _act: Gio.SimpleAction, _param: object) -> None:
        self._execute_privileged([("sync", [])], clear_queue_on_success=False)

    def _on_action_remove_orphans(self, _act: Gio.SimpleAction, _param: object) -> None:
        self._start_clean_orphans()

    def _on_action_clean_cache(self, _act: Gio.SimpleAction, _param: object) -> None:
        show_confirm_dialog(
            parent=self,
            heading="Clean Package Cache?",
            body="This runs `xbps-remove -O` to remove obsolete cached package archives from /var/cache/xbps.",
            confirm_label="Clean Cache",
            destructive=False,
            on_confirm=lambda: self._execute_privileged(
                [("clean-cache", [])], clear_queue_on_success=False
            ),
        )

    def _on_action_pkgdb_check(self, _act: Gio.SimpleAction, _param: object) -> None:
        self._execute_privileged([("pkgdb-check", [])], clear_queue_on_success=False)

    def _on_action_reconfigure_all(self, _act: Gio.SimpleAction, _param: object) -> None:
        show_confirm_dialog(
            parent=self,
            heading="Reconfigure All Packages?",
            body="This runs `xbps-reconfigure -a` to re-run install/configuration hooks for all installed packages.",
            confirm_label="Reconfigure",
            destructive=False,
            on_confirm=lambda: self._execute_privileged(
                [("reconfigure", [])], clear_queue_on_success=False
            ),
        )

    def _on_action_view_repos(self, _act: Gio.SimpleAction, _param: object) -> None:
        def _on_loaded(repos: List[RepoInfo], err: str) -> bool:
            show_repositories_dialog(self, repos, err)
            return False

        self._backend.fetch_repositories_async(
            lambda repos, err: GLib.idle_add(_on_loaded, repos, err)
        )

    def _on_action_shortcuts(self, _act: Gio.SimpleAction, _param: object) -> None:
        show_shortcuts_dialog(self)

    def _on_action_about(self, _act: Gio.SimpleAction, _param: object) -> None:
        about = Adw.AboutDialog()
        about.set_application_name(APP_NAME)
        about.set_application_icon("system-software-install-symbolic")
        about.set_version(__version__)
        about.set_comments(
            "Fast, lightweight, native GTK4/Libadwaita XBPS package manager for Void Linux."
        )
        about.set_license_type(Gtk.License.MIT_X11)
        about.present(self)

    def _show_toast(self, message: str) -> None:
        toast = Adw.Toast.new(message)
        toast.set_timeout(3)
        self._toast_overlay.add_toast(toast)
