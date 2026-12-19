"""Asynchronous XBPS backend for VoidPkg.

Executes all read-only XBPS queries in background threads, performs unprivileged
dry-runs before transactions, and streams privileged operations via pkexec.
"""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from voidpkg import HELPER_BIN
from voidpkg.parser import (
    DryRunSummary,
    PackageDetails,
    RepoCatalogEntry,
    RepoInfo,
    TransactionItem,
    format_short_date,
    is_valid_pkgname,
    parse_dependency_list,
    parse_dry_run,
    parse_file_list,
    parse_installed_list,
    parse_package_details,
    parse_pkgver_lines,
    parse_repo_search,
    parse_repositories,
    parse_updates_dry_run,
    parse_xbps_date,
)


@dataclass
class CatalogSnapshot:
    """Merged in-memory snapshot of all Void Linux packages and states."""

    packages: List[dict] = field(default_factory=list)
    counts: Dict[str, int] = field(default_factory=dict)
    installed_versions: Dict[str, str] = field(default_factory=dict)
    update_names: List[str] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)


@dataclass
class LazyDetailBundle:
    """Lazily fetched details, dependencies, reverse deps, and files for one package."""

    name: str
    details: PackageDetails
    dependencies: List[Tuple[str, str]] = field(default_factory=list)
    reverse_dependencies: List[Tuple[str, str]] = field(default_factory=list)
    files: List[str] = field(default_factory=list)


def _run_ro(cmd: Sequence[str], timeout: float = 30.0) -> Tuple[int, str, str]:
    """Run a read-only XBPS command with shell=False and C locale."""
    env = os.environ.copy()
    env["LC_ALL"] = "C"
    try:
        proc = subprocess.run(
            list(cmd),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            shell=False,
            timeout=timeout,
            env=env,
        )
        return proc.returncode, proc.stdout, proc.stderr
    except FileNotFoundError:
        return 127, "", f"Command not found: {cmd[0]}"
    except subprocess.TimeoutExpired:
        return 124, "", f"Command timed out: {' '.join(cmd)}"
    except OSError as exc:
        return 1, "", str(exc)


def resolve_helper_path() -> str:
    """Return installed voidpkg-helper path, falling back to local checkout path."""
    if os.path.isfile(HELPER_BIN) and os.access(HELPER_BIN, os.X_OK):
        return HELPER_BIN
    repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    local_helper = os.path.join(repo_root, "bin", "voidpkg-helper")
    if os.path.isfile(local_helper) and os.access(local_helper, os.X_OK):
        return local_helper
    return HELPER_BIN


class XbpsBackend:
    """Manages non-blocking XBPS queries, dry-run previews, and pkexec execution."""

    def __init__(self) -> None:
        self._active_proc: Optional[subprocess.Popen[str]] = None
        self._proc_lock = threading.Lock()
        self._cancel_requested = False

    def load_catalog_sync(self) -> CatalogSnapshot:
        """Fetch all bulk XBPS datasets concurrently in worker threads and merge."""
        commands = {
            "installed": ["xbps-query", "-l"],
            "manual": ["xbps-query", "-m"],
            "orphans": ["xbps-query", "-O"],
            "held": ["xbps-query", "-H"],
            "updates": ["xbps-install", "-un"],
            "catalog": ["xbps-query", "-Rs", ""],
        }

        outputs: Dict[str, Tuple[int, str, str]] = {}
        with ThreadPoolExecutor(max_workers=6, thread_name_prefix="xbps-bulk") as pool:
            futures = {key: pool.submit(_run_ro, cmd, 45.0) for key, cmd in commands.items()}
            for key, fut in futures.items():
                outputs[key] = fut.result()

        errors: List[str] = []
        for key, (rc, _out, err) in outputs.items():
            if rc == 127:
                errors.append(err.strip())
            elif rc != 0 and key in ("installed", "catalog") and err.strip():
                errors.append(f"{key}: {err.strip()}")

        installed_map = parse_installed_list(outputs["installed"][1])
        manual_set = parse_pkgver_lines(outputs["manual"][1])
        orphan_set = parse_pkgver_lines(outputs["orphans"][1])
        held_set = parse_pkgver_lines(outputs["held"][1])
        updates_map = parse_updates_dry_run(outputs["updates"][1])
        catalog_map = parse_repo_search(outputs["catalog"][1])

        all_names = sorted(set(catalog_map.keys()) | set(installed_map.keys()))

        packages: List[dict] = []
        installed_versions: Dict[str, str] = {}
        update_names: List[str] = []

        count_installed = 0
        count_manual = 0
        count_updates = 0
        count_orphans = 0
        count_held = 0

        for name in all_names:
            inst = installed_map.get(name)
            cat = catalog_map.get(name)
            upd = updates_map.get(name)

            is_installed = inst is not None
            is_manual = name in manual_set
            is_orphan = name in orphan_set
            is_held = name in held_set

            if inst is not None:
                version = inst.version
                short_desc = inst.short_desc or (cat.short_desc if cat else "")
                installed_versions[name] = inst.version
            elif cat is not None:
                version = cat.version
                short_desc = cat.short_desc
            else:
                continue

            update_version = upd.version if upd is not None else ""

            if is_installed:
                count_installed += 1
            if is_manual:
                count_manual += 1
            if update_version:
                count_updates += 1
                update_names.append(name)
            if is_orphan:
                count_orphans += 1
            if is_held:
                count_held += 1

            packages.append(
                {
                    "name": name,
                    "version": version,
                    "short_desc": short_desc,
                    "installed": is_installed,
                    "manual": is_manual,
                    "orphan": is_orphan,
                    "held": is_held,
                    "update_version": update_version,
                }
            )

        counts = {
            "all": len(packages),
            "installed": count_installed,
            "manual": count_manual,
            "updates": count_updates,
            "orphans": count_orphans,
            "held": count_held,
        }

        return CatalogSnapshot(
            packages=packages,
            counts=counts,
            installed_versions=installed_versions,
            update_names=update_names,
            errors=errors,
        )

    def load_catalog_async(
        self,
        on_complete: Callable[[CatalogSnapshot], None],
    ) -> None:
        """Load the full catalog on a daemon thread and invoke on_complete(snapshot)."""

        def _worker() -> None:
            snapshot = self.load_catalog_sync()
            on_complete(snapshot)

        threading.Thread(target=_worker, name="voidpkg-catalog", daemon=True).start()

    def fetch_update_dates_async(
        self,
        pkg_names: Sequence[str],
        on_complete: Callable[[Dict[str, Tuple[str, int]]], None],
    ) -> None:
        """Concurrently fetch remote `build-date` for upgradable packages only.

        Runs `xbps-query -Rp build-date -- <pkg>` across a bounded worker pool
        so sorting Updates by latest date never blocks initial startup.
        """
        valid_names = [n for n in pkg_names if is_valid_pkgname(n)]
        if not valid_names:
            on_complete({})
            return

        def _fetch_one(pkg: str) -> Tuple[str, str, int]:
            rc, out, _ = _run_ro(["xbps-query", "-R", "-p", "build-date", pkg], 10.0)
            if rc != 0:
                return pkg, "", 0
            raw = out.strip().splitlines()[0].strip() if out.strip() else ""
            return pkg, format_short_date(raw), parse_xbps_date(raw)

        def _worker() -> None:
            dates: Dict[str, Tuple[str, int]] = {}
            with ThreadPoolExecutor(max_workers=8, thread_name_prefix="xbps-dates") as pool:
                for pkg, short_date, ts in pool.map(_fetch_one, valid_names):
                    if short_date or ts:
                        dates[pkg] = (short_date, ts)
            on_complete(dates)

        threading.Thread(target=_worker, name="voidpkg-update-dates", daemon=True).start()

    def search_remote_async(
        self,
        query: str,
        on_complete: Callable[[List[RepoCatalogEntry], str], None],
    ) -> None:
        """Run `xbps-query -Rs -- <query>` asynchronously for live remote search."""

        def _worker() -> None:
            term = query.strip()
            rc, out, err = _run_ro(["xbps-query", "-Rs", "--", term], 25.0)
            if rc != 0 and not out.strip():
                on_complete([], err.strip())
                return
            entries = sorted(parse_repo_search(out).values(), key=lambda e: e.name)
            on_complete(entries, "")

        threading.Thread(target=_worker, name="voidpkg-search", daemon=True).start()

    def fetch_details_sync(self, name: str, is_installed: bool) -> LazyDetailBundle:
        """Fetch metadata, dependencies, reverse deps, and files lazily for a package."""
        if not is_valid_pkgname(name):
            return LazyDetailBundle(name=name, details=PackageDetails(name=name))

        if is_installed:
            info_cmd = ["xbps-query", "-S", "--", name]
            deps_cmd = ["xbps-query", "-x", "--", name]
            rdeps_cmd = ["xbps-query", "-X", "--", name]
            files_cmd: Optional[List[str]] = ["xbps-query", "-f", "--", name]
        else:
            info_cmd = ["xbps-query", "-R", "--", name]
            deps_cmd = ["xbps-query", "-Rx", "--", name]
            rdeps_cmd = ["xbps-query", "-RX", "--", name]
            files_cmd = None

        with ThreadPoolExecutor(max_workers=4, thread_name_prefix="xbps-detail") as pool:
            f_info = pool.submit(_run_ro, info_cmd, 15.0)
            f_deps = pool.submit(_run_ro, deps_cmd, 15.0)
            f_rdeps = pool.submit(_run_ro, rdeps_cmd, 15.0)
            f_files = pool.submit(_run_ro, files_cmd, 20.0) if files_cmd else None

            rc_info, out_info, _ = f_info.result()
            if rc_info != 0 and is_installed:
                _, out_info, _ = _run_ro(["xbps-query", "-R", "--", name], 15.0)

            _, out_deps, _ = f_deps.result()
            _, out_rdeps, _ = f_rdeps.result()
            out_files = f_files.result()[1] if f_files else ""

        details = parse_package_details(name, out_info)
        deps = parse_dependency_list(out_deps)
        rdeps = parse_dependency_list(out_rdeps)
        files = parse_file_list(out_files) if is_installed else []

        return LazyDetailBundle(
            name=name,
            details=details,
            dependencies=deps,
            reverse_dependencies=rdeps,
            files=files,
        )

    def fetch_details_async(
        self,
        name: str,
        is_installed: bool,
        on_complete: Callable[[LazyDetailBundle], None],
    ) -> None:
        """Run lazy detail fetch in a background thread."""

        def _worker() -> None:
            bundle = self.fetch_details_sync(name, is_installed)
            on_complete(bundle)

        threading.Thread(target=_worker, name="voidpkg-detail", daemon=True).start()

    def fetch_repositories_async(
        self,
        on_complete: Callable[[List[RepoInfo], str], None],
    ) -> None:
        """Fetch active XBPS repositories (`xbps-query -L`) asynchronously."""

        def _worker() -> None:
            rc, out, err = _run_ro(["xbps-query", "-L"], 15.0)
            repos = parse_repositories(out) if rc == 0 else []
            on_complete(repos, err.strip() if rc != 0 else "")

        threading.Thread(target=_worker, name="voidpkg-repos", daemon=True).start()

    def dry_run_steps_sync(
        self,
        steps: Sequence[Tuple[str, List[str]]],
        installed_versions: Optional[Dict[str, str]] = None,
    ) -> Tuple[DryRunSummary, str]:
        """Run unprivileged XBPS dry-run commands for one or more transaction steps."""
        combined_items: List[TransactionItem] = []
        raw_parts: List[str] = []
        errors: List[str] = []

        for subcmd, pkgs in steps:
            for p in pkgs:
                if not is_valid_pkgname(p):
                    return DryRunSummary(), f"Invalid package name: {p}"

            cmd: Optional[List[str]] = None
            if subcmd == "install":
                cmd = ["xbps-install", "-n", "--", *pkgs]
            elif subcmd == "reinstall":
                cmd = ["xbps-install", "-nf", "--", *pkgs]
            elif subcmd == "remove":
                cmd = ["xbps-remove", "-n", "--", *pkgs]
            elif subcmd == "remove-recursive":
                cmd = ["xbps-remove", "-Rn", "--", *pkgs]
            elif subcmd == "upgrade":
                cmd = ["xbps-install", "-un"]
            elif subcmd == "upgrade-pkg":
                cmd = ["xbps-install", "-un", "--", *pkgs]
            elif subcmd == "clean-orphans":
                cmd = ["xbps-remove", "-on"]
            else:
                continue

            rc, out, err = _run_ro(cmd, 30.0)
            if out.strip():
                raw_parts.append(out.strip())
            if rc != 0 and err.strip():
                errors.append(err.strip())

            part_summary = parse_dry_run(out, installed_versions=installed_versions)
            combined_items.extend(part_summary.items)

        merged = DryRunSummary(
            items=combined_items,
            raw_output="\n".join(raw_parts),
        )
        return merged, "\n".join(errors)

    def dry_run_steps_async(
        self,
        steps: Sequence[Tuple[str, List[str]]],
        installed_versions: Optional[Dict[str, str]],
        on_complete: Callable[[DryRunSummary, str], None],
    ) -> None:
        """Execute unprivileged dry-run preview in a background thread."""

        def _worker() -> None:
            summary, err = self.dry_run_steps_sync(steps, installed_versions)
            on_complete(summary, err)

        threading.Thread(target=_worker, name="voidpkg-dryrun", daemon=True).start()

    @property
    def is_busy(self) -> bool:
        with self._proc_lock:
            return self._active_proc is not None and self._active_proc.poll() is None

    def cancel_active_operation(self) -> bool:
        """Attempt to gracefully cancel the active privileged operation."""
        with self._proc_lock:
            proc = self._active_proc
            if proc is None or proc.poll() is not None:
                return False
            self._cancel_requested = True
            try:
                proc.send_signal(signal.SIGTERM)
                return True
            except OSError:
                return False

    def run_privileged_steps_async(
        self,
        steps: Sequence[Tuple[str, List[str]]],
        on_line: Callable[[str], None],
        on_complete: Callable[[int, bool], None],
    ) -> None:
        """Execute privileged helper steps via pkexec, streaming output line-by-line."""

        def _worker() -> None:
            pkexec = shutil.which("pkexec")
            if not pkexec:
                on_line("[VoidPkg Error] pkexec not found. Install polkit on Void Linux.\n")
                on_complete(127, False)
                return

            helper = resolve_helper_path()
            if not os.path.isfile(helper):
                on_line(f"[VoidPkg Error] Privileged helper not found at {helper}.\n")
                on_complete(127, False)
                return

            self._cancel_requested = False
            final_rc = 0

            for subcmd, pkgs in steps:
                for p in pkgs:
                    if not is_valid_pkgname(p):
                        on_line(f"[VoidPkg Error] Rejected invalid package name: {p}\n")
                        on_complete(2, False)
                        return

                cmd = [pkexec, helper, subcmd, *pkgs]
                on_line(f"==> Running: voidpkg-helper {subcmd} {' '.join(pkgs)}\n".rstrip() + "\n")

                try:
                    proc = subprocess.Popen(
                        cmd,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT,
                        text=True,
                        bufsize=1,
                        shell=False,
                    )
                except OSError as exc:
                    on_line(f"[VoidPkg Error] Failed to launch pkexec: {exc}\n")
                    on_complete(1, False)
                    return

                with self._proc_lock:
                    self._active_proc = proc

                assert proc.stdout is not None
                for line in proc.stdout:
                    on_line(line)

                rc = proc.wait()
                with self._proc_lock:
                    self._active_proc = None

                if self._cancel_requested:
                    on_line("[VoidPkg] Operation cancelled.\n")
                    on_complete(130, True)
                    return

                if rc != 0:
                    if rc in (126, 127):
                        on_line("[VoidPkg] Authentication was cancelled or denied.\n")
                    else:
                        on_line(f"[VoidPkg] Command exited with status {rc}.\n")
                    final_rc = rc
                    break

            on_complete(final_rc, False)

        threading.Thread(target=_worker, name="voidpkg-exec", daemon=True).start()
