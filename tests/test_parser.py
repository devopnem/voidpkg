"""Unit tests for VoidPkg XBPS output parsers, config, and helper argument validation."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import os
import tempfile
import unittest
from pathlib import Path

from voidpkg.config import (
    DEFAULT_FONT_SIZE,
    DEFAULT_UPDATES_SORT,
    MAX_FONT_SIZE,
    MIN_FONT_SIZE,
    AppConfig,
    clamp_font_size,
    normalize_updates_sort,
)
from voidpkg.parser import (
    format_bytes,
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
    parse_size_to_bytes,
    parse_updates_dry_run,
    parse_xbps_date,
    split_pkgver,
)

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _load_helper_module():
    helper_path = os.path.join(REPO_ROOT, "bin", "voidpkg-helper")
    loader = importlib.machinery.SourceFileLoader("voidpkg_helper", helper_path)
    spec = importlib.util.spec_from_loader("voidpkg_helper", loader)
    assert spec is not None
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


class TestPkgverSplitting(unittest.TestCase):
    def test_hyphenated_and_special_names(self) -> None:
        cases = [
            ("gtk+3-devel-3.24.43_1", ("gtk+3-devel", "3.24.43_1")),
            ("python3-gobject-3.50.0_1", ("python3-gobject", "3.50.0_1")),
            ("gstreamer1-plugins-bad-1.24.6_1", ("gstreamer1-plugins-bad", "1.24.6_1")),
            ("libstdc++-13.2.0_2", ("libstdc++", "13.2.0_2")),
            ("x264-20191217.2245_2", ("x264", "20191217.2245_2")),
            ("xbps-0.59.2_1", ("xbps", "0.59.2_1")),
            ("linux6.6-headers-6.6.52_1", ("linux6.6-headers", "6.6.52_1")),
            ("unversioned", ("unversioned", "")),
            ("", ("", "")),
        ]
        for raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(split_pkgver(raw), expected)

    def test_pkgname_validation(self) -> None:
        self.assertTrue(is_valid_pkgname("gtk+3-devel"))
        self.assertTrue(is_valid_pkgname("python3-gobject"))
        self.assertTrue(is_valid_pkgname("libstdc++"))
        self.assertTrue(is_valid_pkgname("linux6.6"))
        self.assertFalse(is_valid_pkgname("-rf"))
        self.assertFalse(is_valid_pkgname("--force"))
        self.assertFalse(is_valid_pkgname("foo;rm -rf /"))
        self.assertFalse(is_valid_pkgname("../etc/passwd"))
        self.assertFalse(is_valid_pkgname("pkg name"))
        self.assertFalse(is_valid_pkgname(""))


class TestXbpsQueryParsers(unittest.TestCase):
    SAMPLE_INSTALLED = """\
ii base-system-0.114_2               Void Linux base system meta package
ii gtk+3-devel-3.24.43_1             GTK+ toolkit library (v3) - development files
ii python3-gobject-3.50.0_1          Python3 bindings for GObject
ii xbps-0.59.2_1                     The XBPS package system utilities
uu half-pkg-1.0_1                    Unpacked package example
"""

    SAMPLE_REPO_SEARCH = """\
[*] gtk+3-devel-3.24.43_1 GTK+ toolkit library (v3) - development files
[*] python3-gobject-3.50.0_1 Python3 bindings for GObject
[-] firefox-130.0.1_1 Mozilla Firefox web browser
[-] gstreamer1-plugins-bad-1.24.6_1 Core GStreamer libraries and elements - bad plugins
"""

    SAMPLE_UPDATES = """\
xbps-0.59.2_2 update x86_64-musl https://repo-default.voidlinux.org/current/musl 548321 215432
gtk+3-devel-3.24.43_2 update x86_64-musl https://repo-default.voidlinux.org/current/musl 18432100 3214500
python3-gobject-3.50.0_2 update x86_64-musl https://repo-default.voidlinux.org/current/musl 1245184 312000
new-helper-lib-1.2.0_1 install x86_64-musl https://repo-default.voidlinux.org/current/musl 512000 128000
obsolete-lib-0.4.1_1 remove x86_64-musl - 1048576 0
"""

    SAMPLE_DETAILS = """\
architecture: x86_64-musl
automatic-install: yes
build-date: 2024-09-01 12:34 UTC
filename-sha256: deadbeef1234
filename-size: 3214KB
homepage: https://www.gtk.org/
install-date: 2024-09-05 18:22 CET
installed_size: 18MB
license: LGPL-2.1-or-later
maintainer: Void Linux <void@voidlinux.org>
pkgver: gtk+3-devel-3.24.43_1
repository: https://repo-default.voidlinux.org/current/musl
run_depends:
\tgtk+3>=3.24.43_1
\tglib-devel>=2.80.0_1
short_desc: GTK+ toolkit library (v3) - development files
state: installed
"""

    SAMPLE_REPOS = """\
14820 https://repo-default.voidlinux.org/current/musl (RSA signed)
  412 https://repo-default.voidlinux.org/current/musl/nonfree (RSA signed)
   15 /hostdir/binpkgs (unsigned)
"""

    def test_parse_installed_list(self) -> None:
        parsed = parse_installed_list(self.SAMPLE_INSTALLED)
        self.assertEqual(len(parsed), 5)
        self.assertIn("gtk+3-devel", parsed)
        self.assertEqual(parsed["gtk+3-devel"].version, "3.24.43_1")
        self.assertEqual(parsed["gtk+3-devel"].state, "ii")
        self.assertEqual(
            parsed["python3-gobject"].short_desc, "Python3 bindings for GObject"
        )
        self.assertEqual(parsed["half-pkg"].state, "uu")

    def test_parse_pkgver_lines(self) -> None:
        out = "gtk+3-devel-3.24.43_1\npython3-gobject-3.50.0_1\n\nxbps-0.59.2_1\n"
        names = parse_pkgver_lines(out)
        self.assertEqual(names, {"gtk+3-devel", "python3-gobject", "xbps"})

    def test_parse_repo_search(self) -> None:
        parsed = parse_repo_search(self.SAMPLE_REPO_SEARCH)
        self.assertEqual(len(parsed), 4)
        self.assertTrue(parsed["gtk+3-devel"].installed)
        self.assertTrue(parsed["python3-gobject"].installed)
        self.assertFalse(parsed["firefox"].installed)
        self.assertEqual(parsed["firefox"].version, "130.0.1_1")
        self.assertEqual(
            parsed["gstreamer1-plugins-bad"].version, "1.24.6_1"
        )

    def test_parse_dry_run_and_xbps_self_update(self) -> None:
        installed_vers = {
            "xbps": "0.59.2_1",
            "gtk+3-devel": "3.24.43_1",
            "python3-gobject": "3.50.0_1",
        }
        summary = parse_dry_run(self.SAMPLE_UPDATES, installed_versions=installed_vers)
        self.assertEqual(len(summary.to_upgrade), 3)
        self.assertEqual(len(summary.to_install), 1)
        self.assertEqual(len(summary.to_remove), 1)
        self.assertTrue(summary.needs_xbps_self_update)
        self.assertEqual(
            summary.total_download_bytes, 215432 + 3214500 + 312000 + 128000
        )
        expected_delta = (548321 + 18432100 + 1245184 + 512000) - 1048576
        self.assertEqual(summary.disk_delta_bytes, expected_delta)
        self.assertEqual(summary.to_upgrade[0].current_version, "0.59.2_1")
        self.assertEqual(summary.to_upgrade[0].version, "0.59.2_2")

        no_xbps = "\n".join(self.SAMPLE_UPDATES.splitlines()[1:])
        summary2 = parse_dry_run(no_xbps)
        self.assertFalse(summary2.needs_xbps_self_update)

    def test_parse_updates_dry_run(self) -> None:
        updates = parse_updates_dry_run(self.SAMPLE_UPDATES)
        self.assertEqual(set(updates.keys()), {"xbps", "gtk+3-devel", "python3-gobject"})
        self.assertEqual(updates["python3-gobject"].version, "3.50.0_2")

    def test_parse_package_details(self) -> None:
        details = parse_package_details("gtk+3-devel", self.SAMPLE_DETAILS)
        self.assertEqual(details.name, "gtk+3-devel")
        self.assertEqual(details.version, "3.24.43_1")
        self.assertEqual(details.architecture, "x86_64-musl")
        self.assertEqual(details.license, "LGPL-2.1-or-later")
        self.assertEqual(details.homepage, "https://www.gtk.org/")
        self.assertEqual(details.installed_size, "18MB")
        self.assertTrue(details.automatic_install)
        self.assertFalse(details.hold)

    def test_parse_dependency_list(self) -> None:
        runtime_out = "musl>=1.2.4_1\ngtk4>=4.14.0_1\npython3-gobject>=3.50.0_1\n"
        deps = parse_dependency_list(runtime_out)
        self.assertEqual(
            deps,
            [
                ("musl", "musl>=1.2.4_1"),
                ("gtk4", "gtk4>=4.14.0_1"),
                ("python3-gobject", "python3-gobject>=3.50.0_1"),
            ],
        )

        rdeps_out = "gnome-shell-46.3_1\ngtk+3-devel-3.24.43_1\n"
        rdeps = parse_dependency_list(rdeps_out)
        self.assertEqual(
            rdeps,
            [
                ("gnome-shell", "gnome-shell-46.3_1"),
                ("gtk+3-devel", "gtk+3-devel-3.24.43_1"),
            ],
        )

    def test_parse_file_list(self) -> None:
        out = "/usr/bin/voidpkg\n/usr/lib/libgtk-3.so -> libgtk-3.so.0\n\n"
        self.assertEqual(
            parse_file_list(out),
            ["/usr/bin/voidpkg", "/usr/lib/libgtk-3.so -> libgtk-3.so.0"],
        )

    def test_parse_repositories(self) -> None:
        repos = parse_repositories(self.SAMPLE_REPOS)
        self.assertEqual(len(repos), 3)
        self.assertEqual(repos[0].package_count, 14820)
        self.assertEqual(repos[0].signature, "RSA signed")
        self.assertEqual(repos[2].url, "/hostdir/binpkgs")
        self.assertEqual(repos[2].signature, "unsigned")

    def test_size_helpers(self) -> None:
        self.assertEqual(parse_size_to_bytes("1024"), 1024)
        self.assertEqual(parse_size_to_bytes("10 MiB"), 10 * 1024 * 1024)
        self.assertEqual(parse_size_to_bytes("-"), 0)
        self.assertEqual(format_bytes(1536), "1.5 KiB")
        self.assertEqual(format_bytes(2048, signed=True), "+2.0 KiB")
        self.assertEqual(format_bytes(-2048, signed=True), "-2.0 KiB")

    def test_parse_xbps_date_and_ordering(self) -> None:
        ts_old = parse_xbps_date("2026-12-10 08:15 UTC")
        ts_mid = parse_xbps_date("2026-12-15 14:30:05 +0000")
        ts_new = parse_xbps_date("2026-12-18 22:45 UTC")
        ts_off = parse_xbps_date("2026-12-18 23:45 +0100")

        self.assertGreater(ts_mid, ts_old)
        self.assertGreater(ts_new, ts_mid)
        self.assertEqual(ts_new, ts_off)
        self.assertEqual(parse_xbps_date(""), 0)
        self.assertEqual(parse_xbps_date("not-a-date"), 0)

        self.assertEqual(format_short_date("2026-12-18 22:45 UTC"), "2026-12-18")
        self.assertEqual(format_short_date(""), "")

        # Verify sorting by latest date descending puts newest first
        sample = [
            ("alpha", ts_old),
            ("zebra", ts_new),
            ("middle", ts_mid),
            ("unknown", 0),
        ]
        by_latest = sorted(sample, key=lambda x: (-x[1], x[0]))
        self.assertEqual(
            [name for name, _ in by_latest],
            ["zebra", "middle", "alpha", "unknown"],
        )


class TestAppConfig(unittest.TestCase):
    def test_clamp_and_persistence(self) -> None:
        self.assertEqual(clamp_font_size(5), MIN_FONT_SIZE)
        self.assertEqual(clamp_font_size(99), MAX_FONT_SIZE)
        self.assertEqual(clamp_font_size(18), 18)
        self.assertEqual(normalize_updates_sort("latest"), "latest")
        self.assertEqual(normalize_updates_sort("oldest"), "oldest")
        self.assertEqual(normalize_updates_sort("name"), "name")
        self.assertEqual(normalize_updates_sort("invalid"), DEFAULT_UPDATES_SORT)

        with tempfile.TemporaryDirectory() as tmp:
            cfg_file = Path(tmp) / "voidpkg" / "config.json"
            default_cfg = AppConfig.load(cfg_file)
            self.assertEqual(default_cfg.font_size, DEFAULT_FONT_SIZE)
            self.assertEqual(default_cfg.updates_sort, DEFAULT_UPDATES_SORT)

            default_cfg.font_size = 18
            default_cfg.updates_sort = "oldest"
            default_cfg.save(cfg_file)

            reloaded = AppConfig.load(cfg_file)
            self.assertEqual(reloaded.font_size, 18)
            self.assertEqual(reloaded.updates_sort, "oldest")


class TestHelperValidation(unittest.TestCase):
    def setUp(self) -> None:
        self.helper = _load_helper_module()

    def test_valid_commands(self) -> None:
        self.assertEqual(
            self.helper.validate_args(["install", "gtk+3-devel", "python3-gobject"]),
            ("install", ["gtk+3-devel", "python3-gobject"]),
        )
        self.assertEqual(self.helper.validate_args(["upgrade"]), ("upgrade", []))
        self.assertEqual(self.helper.validate_args(["sync"]), ("sync", []))
        self.assertEqual(self.helper.validate_args(["clean-orphans"]), ("clean-orphans", []))
        self.assertEqual(self.helper.validate_args(["hold", "linux6.6"]), ("hold", ["linux6.6"]))
        self.assertEqual(
            self.helper.validate_args(["upgrade-pkg", "firefox"]),
            ("upgrade-pkg", ["firefox"]),
        )
        self.assertEqual(
            self.helper.validate_args(["upgrade-pkg", "gtk+3-devel", "python3-gobject"]),
            ("upgrade-pkg", ["gtk+3-devel", "python3-gobject"]),
        )

    def test_rejects_unsafe_arguments(self) -> None:
        bad_cases = [
            [],
            ["shell-escape"],
            ["install"],
            ["upgrade", "extra-arg"],
            ["install", "--force"],
            ["install", "foo;id"],
            ["remove", "pkg$(whoami)"],
            ["install", "pkg|cat"],
            ["hold", "../etc/shadow"],
            ["upgrade-pkg"],
            ["upgrade-pkg", "--force"],
            ["upgrade-pkg", "firefox;id"],
        ]
        for argv in bad_cases:
            with self.subTest(argv=argv):
                with self.assertRaises(ValueError):
                    self.helper.validate_args(argv)


if __name__ == "__main__":
    unittest.main()
