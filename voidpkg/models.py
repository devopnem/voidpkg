"""GObject data models and enums for VoidPkg's virtualized ListView."""

from __future__ import annotations

from enum import Enum

import gi

gi.require_version("GObject", "2.0")
from gi.repository import GObject


class FilterView(str, Enum):
    ALL = "all"
    INSTALLED = "installed"
    MANUAL = "manual"
    UPDATES = "updates"
    ORPHANS = "orphans"
    HELD = "held"
    QUEUE = "queue"


class UpdateSortOrder(str, Enum):
    LATEST = "latest"
    OLDEST = "oldest"
    NAME = "name"


class QueueAction(str, Enum):
    NONE = ""
    INSTALL = "install"
    UPGRADE = "upgrade-pkg"
    REMOVE = "remove"
    REMOVE_RECURSIVE = "remove-recursive"
    REINSTALL = "reinstall"


class PackageItem(GObject.Object):
    """Lightweight GObject row model stored in Gio.ListStore for 15,000+ packages."""

    __gtype_name__ = "VoidPkgPackageItem"

    def __init__(
        self,
        name: str,
        version: str,
        short_desc: str,
        installed: bool = False,
        manual: bool = False,
        orphan: bool = False,
        held: bool = False,
        update_version: str = "",
        update_date: str = "",
        update_timestamp: int = 0,
        queued_action: str = "",
    ) -> None:
        super().__init__()
        self.name: str = name
        self.version: str = version
        self.short_desc: str = short_desc
        self.installed: bool = installed
        self.manual: bool = manual
        self.orphan: bool = orphan
        self.held: bool = held
        self.update_version: str = update_version
        self.update_date: str = update_date
        self.update_timestamp: int = update_timestamp
        self.queued_action: str = queued_action

        # Pre-computed lowercase fields for sub-5ms in-memory filtering
        self.name_lower: str = name.lower()
        self.desc_lower: str = short_desc.lower()

    @property
    def has_update(self) -> bool:
        return bool(self.update_version)

    @property
    def is_queued(self) -> bool:
        return bool(self.queued_action)

    @property
    def version_display(self) -> str:
        if self.update_version:
            base = f"{self.version} \u2192 {self.update_version}"
            if self.update_date:
                return f"{base}  \u00b7  {self.update_date}"
            return base
        return self.version

    @property
    def status_label(self) -> str:
        if self.queued_action:
            labels = {
                QueueAction.INSTALL.value: "Queued: Install",
                QueueAction.UPGRADE.value: "Queued: Upgrade",
                QueueAction.REMOVE.value: "Queued: Remove",
                QueueAction.REMOVE_RECURSIVE.value: "Queued: Remove -R",
                QueueAction.REINSTALL.value: "Queued: Reinstall",
            }
            return labels.get(self.queued_action, "Queued")
        if self.has_update:
            return "Update"
        if self.held:
            return "Held"
        if self.orphan:
            return "Orphan"
        if self.installed:
            return "Manual" if self.manual else "Installed"
        return ""
