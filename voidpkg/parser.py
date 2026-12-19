"""Pure-Python parsers for XBPS command outputs and package identifiers."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Set, Tuple

# Valid XBPS package name: starts with alphanumeric, allows . _ + @ ~ -
VALID_PKGNAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+@~-]{0,127}$")

# Matches `xbps-query -Rs` lines: [*] pkgver description  OR  [-] pkgver description
REPO_SEARCH_RE = re.compile(r"^\[([*\-?])\]\s+(\S+)(?:\s+(.*))?$")

# Matches `xbps-query -l` lines: ii pkgver   description
INSTALLED_LIST_RE = re.compile(r"^([a-zA-Z?]{2})\s+(\S+)(?:\s+(.*))?$")

# Matches `xbps-query -L` lines:  14820 https://repo-default.voidlinux.org/current/musl (RSA signed)
REPO_LIST_RE = re.compile(r"^\s*(\d+)\s+(\S+)(?:\s+\(([^)]+)\))?\s*$")

# Matches dependency version comparators: >=, <=, >, <, =, !=
DEP_COMP_RE = re.compile(r"(>=|<=|!=|>|<|=).*$")

# Matches trailing -<version>_<revision> on a full pkgver
PKGVER_SUFFIX_RE = re.compile(r"-[0-9A-Za-z.+~]+_\d+$")

# Matches human-readable byte sizes such as "45MB", "12.5 KiB", "512B"
SIZE_RE = re.compile(r"^\s*([0-9]+(?:\.[0-9]+)?)\s*([KMGTPE]?i?B)?\s*$", re.IGNORECASE)

# Matches XBPS build-date / install-date strings deterministically across musl/glibc
# Examples: "2026-12-18 14:22 UTC", "2024-09-05 18:22:10 +0100", "2026-12-18"
XBPS_DATE_RE = re.compile(
    r"^\s*(\d{4})-(\d{2})-(\d{2})"
    r"(?:[T\s]+(\d{2}):(\d{2})(?::(\d{2}))?)?"
    r"(?:\s*([+-]\d{2}:?\d{2}|[A-Za-z/_-]+))?\s*$"
)

_SIZE_UNITS = {
    "": 1,
    "b": 1,
    "kb": 1000,
    "kib": 1024,
    "mb": 1000**2,
    "mib": 1024**2,
    "gb": 1000**3,
    "gib": 1024**3,
    "tb": 1000**4,
    "tib": 1024**4,
}


@dataclass(slots=True)
class InstalledEntry:
    state: str
    name: str
    version: str
    pkgver: str
    short_desc: str


@dataclass(slots=True)
class RepoCatalogEntry:
    installed: bool
    name: str
    version: str
    pkgver: str
    short_desc: str


@dataclass(slots=True)
class TransactionItem:
    name: str
    version: str
    pkgver: str
    action: str  # install, update, reinstall, downgrade, remove, hold, configure
    arch: str = ""
    repo: str = ""
    installed_size: int = 0
    download_size: int = 0
    current_version: str = ""


@dataclass
class DryRunSummary:
    items: List[TransactionItem] = field(default_factory=list)
    raw_output: str = ""

    @property
    def to_install(self) -> List[TransactionItem]:
        return [i for i in self.items if i.action == "install"]

    @property
    def to_upgrade(self) -> List[TransactionItem]:
        return [i for i in self.items if i.action in ("update", "upgrade")]

    @property
    def to_reinstall(self) -> List[TransactionItem]:
        return [i for i in self.items if i.action == "reinstall"]

    @property
    def to_downgrade(self) -> List[TransactionItem]:
        return [i for i in self.items if i.action == "downgrade"]

    @property
    def to_remove(self) -> List[TransactionItem]:
        return [i for i in self.items if i.action == "remove"]

    @property
    def total_download_bytes(self) -> int:
        return sum(
            i.download_size
            for i in self.items
            if i.action in ("install", "update", "upgrade", "reinstall", "downgrade")
        )

    @property
    def disk_delta_bytes(self) -> int:
        added = sum(
            i.installed_size
            for i in self.items
            if i.action in ("install", "update", "upgrade", "downgrade")
        )
        removed = sum(i.installed_size for i in self.items if i.action == "remove")
        return added - removed

    @property
    def needs_xbps_self_update(self) -> bool:
        return any(
            i.name == "xbps" and i.action in ("update", "upgrade")
            for i in self.items
        )

    @property
    def is_empty(self) -> bool:
        return len(self.items) == 0


@dataclass(slots=True)
class RepoInfo:
    package_count: int
    url: str
    signature: str


@dataclass
class PackageDetails:
    name: str
    pkgver: str = ""
    version: str = ""
    short_desc: str = ""
    installed_size: str = ""
    filename_size: str = ""
    homepage: str = ""
    license: str = ""
    architecture: str = ""
    install_date: str = ""
    build_date: str = ""
    repository: str = ""
    maintainer: str = ""
    state: str = ""
    automatic_install: bool = False
    hold: bool = False
    raw_fields: Dict[str, str] = field(default_factory=dict)


def split_pkgver(pkgver: str) -> Tuple[str, str]:
    """Split an XBPS pkgver string into (pkgname, version_revision)."""
    text = pkgver.strip()
    if not text:
        return "", ""
    idx = text.rfind("-")
    if idx <= 0 or idx == len(text) - 1:
        return text, ""
    return text[:idx], text[idx + 1 :]


def is_valid_pkgname(name: str) -> bool:
    """Validate an XBPS package name against strict safe characters."""
    if not name or name.startswith("-") or ".." in name:
        return False
    return bool(VALID_PKGNAME_RE.match(name))


def parse_xbps_date(date_str: str) -> int:
    """Parse an XBPS `build-date` / `install-date` string into a UTC Unix timestamp.

    Returns 0 if the input is empty or cannot be parsed.
    """
    text = date_str.strip()
    if not text:
        return 0
    m = XBPS_DATE_RE.match(text)
    if not m:
        return 0
    year, month, day = int(m.group(1)), int(m.group(2)), int(m.group(3))
    hour = int(m.group(4)) if m.group(4) is not None else 0
    minute = int(m.group(5)) if m.group(5) is not None else 0
    second = int(m.group(6)) if m.group(6) is not None else 0
    tz_token = m.group(7) or ""

    tz = timezone.utc
    if tz_token and tz_token[0] in ("+", "-"):
        clean = tz_token.replace(":", "")
        if len(clean) == 5 and clean[1:].isdigit():
            sign = 1 if clean[0] == "+" else -1
            off_h = int(clean[1:3])
            off_m = int(clean[3:5])
            tz = timezone(timedelta(minutes=sign * (off_h * 60 + off_m)))

    try:
        dt = datetime(year, month, day, hour, minute, second, tzinfo=tz)
    except ValueError:
        return 0
    return int(dt.timestamp())


def format_short_date(date_str: str) -> str:
    """Extract a compact YYYY-MM-DD display date from an XBPS date string."""
    text = date_str.strip()
    if not text:
        return ""
    m = XBPS_DATE_RE.match(text)
    if not m:
        return text[:10]
    return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"


def parse_size_to_bytes(value: str) -> int:
    """Parse an integer byte count or XBPS size string (e.g. '45MB') into bytes."""
    text = value.strip()
    if not text or text == "-":
        return 0
    if text.isdigit():
        return int(text)
    m = SIZE_RE.match(text)
    if not m:
        return 0
    num = float(m.group(1))
    unit = (m.group(2) or "").lower()
    return int(num * _SIZE_UNITS.get(unit, 1))


def format_bytes(num_bytes: int, signed: bool = False) -> str:
    """Format a byte count into a compact human-readable string."""
    sign = ""
    if num_bytes < 0:
        sign = "-"
        num = float(-num_bytes)
    else:
        if signed and num_bytes > 0:
            sign = "+"
        num = float(num_bytes)

    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if num < 1024.0 or unit == "TiB":
            if unit == "B":
                return f"{sign}{int(num)} {unit}"
            return f"{sign}{num:.1f} {unit}"
        num /= 1024.0
    return f"{sign}{int(num_bytes)} B"


def parse_installed_list(output: str) -> Dict[str, InstalledEntry]:
    """Parse `xbps-query -l` output into a dict keyed by package name."""
    result: Dict[str, InstalledEntry] = {}
    for line in output.splitlines():
        line = line.strip()
        if not line:
            continue
        m = INSTALLED_LIST_RE.match(line)
        if not m:
            continue
        state, pkgver, desc = m.group(1), m.group(2), (m.group(3) or "").strip()
        name, version = split_pkgver(pkgver)
        if not name:
            continue
        result[name] = InstalledEntry(
            state=state,
            name=name,
            version=version,
            pkgver=pkgver,
            short_desc=desc,
        )
    return result


def parse_pkgver_lines(output: str) -> Set[str]:
    """Parse line-delimited pkgver lists (`xbps-query -m`, `-O`, `-H`) into package names."""
    names: Set[str] = set()
    for line in output.splitlines():
        token = line.strip()
        if not token:
            continue
        first = token.split()[0]
        name, _ = split_pkgver(first)
        if name:
            names.add(name)
    return names


def parse_repo_search(output: str) -> Dict[str, RepoCatalogEntry]:
    """Parse `xbps-query -Rs ""` output into a dict keyed by package name."""
    result: Dict[str, RepoCatalogEntry] = {}
    for line in output.splitlines():
        line = line.strip()
        if not line:
            continue
        m = REPO_SEARCH_RE.match(line)
        if not m:
            continue
        flag, pkgver, desc = m.group(1), m.group(2), (m.group(3) or "").strip()
        name, version = split_pkgver(pkgver)
        if not name:
            continue
        result[name] = RepoCatalogEntry(
            installed=(flag == "*"),
            name=name,
            version=version,
            pkgver=pkgver,
            short_desc=desc,
        )
    return result


def parse_dry_run(
    output: str,
    installed_versions: Optional[Dict[str, str]] = None,
) -> DryRunSummary:
    """Parse `xbps-install -un`, `xbps-install -n ...`, or `xbps-remove -n ...` output."""
    summary = DryRunSummary(raw_output=output)
    known_actions = {
        "install",
        "update",
        "upgrade",
        "reinstall",
        "downgrade",
        "remove",
        "hold",
        "configure",
        "unpack",
    }

    for raw_line in output.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        parts = line.split()
        if len(parts) < 2:
            continue

        pkgver = parts[0]
        action = parts[1].lower()
        if action not in known_actions:
            continue

        name, version = split_pkgver(pkgver)
        if not name:
            continue

        arch = parts[2] if len(parts) >= 3 else ""
        repo = parts[3] if len(parts) >= 4 else ""
        installed_size = parse_size_to_bytes(parts[4]) if len(parts) >= 5 else 0
        download_size = parse_size_to_bytes(parts[5]) if len(parts) >= 6 else 0
        current_ver = (installed_versions or {}).get(name, "")

        summary.items.append(
            TransactionItem(
                name=name,
                version=version,
                pkgver=pkgver,
                action=action,
                arch=arch,
                repo=repo,
                installed_size=installed_size,
                download_size=download_size,
                current_version=current_ver,
            )
        )

    return summary


def parse_updates_dry_run(output: str) -> Dict[str, TransactionItem]:
    """Parse `xbps-install -un` into a dict of upgradable/actionable packages keyed by name."""
    summary = parse_dry_run(output)
    updates: Dict[str, TransactionItem] = {}
    for item in summary.items:
        if item.action in ("update", "upgrade", "downgrade"):
            updates[item.name] = item
    return updates


def parse_package_details(name: str, output: str) -> PackageDetails:
    """Parse `xbps-query -S <pkg>` or `xbps-query -R <pkg>` key-value output."""
    fields: Dict[str, str] = {}
    current_key: Optional[str] = None
    multiline_vals: List[str] = []

    def _flush() -> None:
        nonlocal current_key, multiline_vals
        if current_key is not None and multiline_vals:
            existing = fields.get(current_key, "")
            joined = "\n".join(multiline_vals)
            fields[current_key] = f"{existing}\n{joined}".strip() if existing else joined
        current_key = None
        multiline_vals = []

    for line in output.splitlines():
        if not line.strip():
            continue
        if line[0].isspace() and current_key is not None:
            multiline_vals.append(line.strip())
            continue
        if ":" in line:
            _flush()
            key, val = line.split(":", 1)
            k = key.strip()
            v = val.strip()
            fields[k] = v
            current_key = k

    _flush()

    pkgver = fields.get("pkgver", "")
    parsed_name, version = split_pkgver(pkgver) if pkgver else (name, "")

    return PackageDetails(
        name=parsed_name or name,
        pkgver=pkgver,
        version=version,
        short_desc=fields.get("short_desc", ""),
        installed_size=fields.get("installed_size", ""),
        filename_size=fields.get("filename-size", ""),
        homepage=fields.get("homepage", ""),
        license=fields.get("license", ""),
        architecture=fields.get("architecture", ""),
        install_date=fields.get("install-date", ""),
        build_date=fields.get("build-date", ""),
        repository=fields.get("repository", ""),
        maintainer=fields.get("maintainer", ""),
        state=fields.get("state", ""),
        automatic_install=(fields.get("automatic-install", "").lower() == "yes"),
        hold=(fields.get("hold", "").lower() == "yes"),
        raw_fields=fields,
    )


def parse_dependency_list(output: str) -> List[Tuple[str, str]]:
    """Parse `xbps-query -x` or `xbps-query -X` into list of (package_name, raw_spec)."""
    deps: List[Tuple[str, str]] = []
    seen: Set[Tuple[str, str]] = set()
    for line in output.splitlines():
        spec = line.strip()
        if not spec:
            continue
        stripped = DEP_COMP_RE.sub("", spec).strip()
        if stripped == spec and PKGVER_SUFFIX_RE.search(spec):
            pkg_name, _ = split_pkgver(spec)
        else:
            pkg_name = stripped
        entry = (pkg_name, spec)
        if pkg_name and entry not in seen:
            seen.add(entry)
            deps.append(entry)
    return deps


def parse_file_list(output: str) -> List[str]:
    """Parse `xbps-query -f <pkg>` output into a list of file paths."""
    return [line.strip() for line in output.splitlines() if line.strip()]


def parse_repositories(output: str) -> List[RepoInfo]:
    """Parse `xbps-query -L` output into RepoInfo entries."""
    repos: List[RepoInfo] = []
    for line in output.splitlines():
        if not line.strip():
            continue
        m = REPO_LIST_RE.match(line)
        if m:
            repos.append(
                RepoInfo(
                    package_count=int(m.group(1)),
                    url=m.group(2),
                    signature=(m.group(3) or "unsigned").strip(),
                )
            )
    return repos
