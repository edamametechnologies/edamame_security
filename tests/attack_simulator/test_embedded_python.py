#!/usr/bin/env python3
"""Offline tests of tools/attack_simulator/embedded_python.py: the Python
runtime of the bundles is one named build, and a bundle whose licences are not
complete is refused.

    python3 -m unittest discover -s tests/attack_simulator
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
APP_DIR = REPO / "tools" / "attack_simulator"
sys.path.insert(0, str(APP_DIR))

import embedded_python as ep  # noqa: E402  (from APP_DIR, after sys.path insert)

LINUX = "x86_64-unknown-linux-gnu"
SCRIPTS = ("build_linux.sh", "build_macos_app.sh", "build_windows.ps1")

# The notices generator of this run, when there is one: the tests below put a
# stand-in in its place.
try:
    REAL_GENERATOR = ep.generator()
except ep.BuildError:
    REAL_GENERATOR = None

# A stand-in for the notices generator: it writes what it was asked for.
GENERATOR = """import sys
args = sys.argv[1:]
for name in ("--notices", "--sbom"):
    open(args[args.index(name) + 1], "w").write(" ".join(args))
"""


class ThePin(unittest.TestCase):
    def setUp(self):
        self.pin = ep.load(ep.PIN)
        self.list = ep.load(ep.LIST)["components"]

    def test_one_archive_is_named_for_each_platform(self):
        self.assertEqual(set(self.pin["archives"]), set(ep.PLATFORMS))
        for platform, archive in self.pin["archives"].items():
            start = f"cpython-{self.pin['version']}+{self.pin['tag']}-{platform}-"
            self.assertTrue(archive["name"].startswith(start), archive["name"])
            self.assertRegex(archive["sha256"], r"^[0-9a-f]{64}$")

    def test_the_launcher_starts_this_python(self):
        launcher = (APP_DIR / "launcher.c").read_text(encoding="utf-8")
        minor = ".".join(self.pin["version"].split(".")[:2])
        self.assertEqual(set(re.findall(r"python(3\.\d+)", launcher)), {minor})
        tcl = {e["version"] for e in self.list if e["name"] in ("Tcl", "Tk") and "macos" in e["when"]["platforms"]}
        self.assertEqual({v.rsplit(".", 1)[0] for v in tcl}, set(re.findall(r"lib/t(?:cl|k)(\d\.\d)", launcher)))

    def test_every_text_of_the_list_is_the_one_of_this_build(self):
        names = {Path(name).name for entry in self.list for name in entry["license_files"]}
        self.assertEqual(names, set(self.pin["licenses"]))
        self.assertEqual(names, {p.name for p in ep.LICENSES.iterdir()})
        for name, digest in self.pin["licenses"].items():
            self.assertEqual(ep.text_sha256(ep.LICENSES / name), digest, name)
        cpython = next(e for e in self.list if e["name"] == "CPython")
        self.assertEqual(cpython["version"], self.pin["version"])

    def test_the_notices_generator_takes_the_list_on_every_platform(self):
        # A licence named in the list and absent from its texts stops a build:
        # found here, before one starts.
        if REAL_GENERATOR is None:
            self.skipTest("no notices generator here: set EDAMAME_NOTICES_GENERATOR")
        with tempfile.TemporaryDirectory() as directory:
            for platform in sorted(set(ep.PLATFORMS.values())):
                command = [sys.executable, "-I", "-B", str(REAL_GENERATOR), "generate"]
                command += ["--product", "EDAMAME Attack Simulator", "--version", "9.8.7", "--platform", platform]
                command += ["--repository", str(APP_DIR), "--notices", str(Path(directory) / f"{platform}.txt")]
                command += ["--sbom", str(Path(directory) / f"{platform}.json")]
                command += ["--with", "msvc-runtime"] if platform == "windows" else []
                done = subprocess.run(command, capture_output=True, text=True)
                self.assertEqual(done.returncode, 0, f"{platform}: {done.stdout}{done.stderr}")
                notices = (Path(directory) / f"{platform}.txt").read_text(encoding="utf-8")
                self.assertIn("PYTHON SOFTWARE FOUNDATION LICENSE VERSION 2", notices)

    def test_the_build_scripts_use_the_pin_and_check_the_bundle(self):
        for name in SCRIPTS:
            text = (APP_DIR / name).read_text(encoding="utf-8")
            code = "\n".join(line for line in text.splitlines() if not line.strip().startswith("#"))
            self.assertNotIn("uv python", code, name)
            # The runtime is unpacked beside the bundle: under the temporary
            # directory, a download of executables is what a build job's
            # security gate reports.
            self.assertNotIn("mktemp", code, name)
            self.assertLess(code.index(" fetch "), code.index(" finish "), name)
            # Sealed after the check: the archive, and on macOS the signature.
            for seal in ("codesign ", "tar -C", "Compress-Archive"):
                if seal in code:
                    self.assertLess(code.index(" finish "), code.index(seal), f"{name}: {seal}")


class ABundle(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.runtime = self.root / "bundle" / "python"
        self.modules = self.runtime / "lib" / "python3.11" / "lib-dynload"
        self.modules.mkdir(parents=True)
        self.licence = self.runtime / "lib" / "python3.11" / "LICENSE.txt"
        self.licence.write_text("terms " * 500)
        (self.modules / "_ssl.cpython-311-x86_64-linux-gnu.so").write_text("")
        generator = self.root / "notices.py"
        generator.write_text(GENERATOR)
        os.environ["EDAMAME_NOTICES_GENERATOR"] = str(generator)
        self.addCleanup(os.environ.pop, "EDAMAME_NOTICES_GENERATOR")

    def finish(self, platform=LINUX):
        errors = io.StringIO()
        with contextlib.redirect_stderr(errors):
            status = ep.main(["finish", platform, str(self.root / "bundle"), "9.8.7"])
        return status, errors.getvalue()

    def refused(self, message, platform=LINUX):
        status, errors = self.finish(platform)
        self.assertEqual(status, 1)
        self.assertIn(message, errors)
        self.assertFalse((self.root / "bundle" / "third-party-notices.txt").exists())

    def test_it_names_its_python_build_and_carries_the_notices(self):
        self.assertEqual(self.finish(), (0, ""))
        pin = ep.load(ep.PIN)
        record = json.loads((self.runtime / "python-build.json").read_text())
        self.assertEqual((record["python"], record["build"]), (pin["version"], pin["tag"]))
        self.assertEqual(record["sha256"], pin["archives"][LINUX]["sha256"])
        self.assertTrue(record["url"].endswith(f"/{pin['tag']}/{record['archive'].replace('+', '%2B')}"))
        for name in ("third-party-notices.txt", "sbom.cdx.json"):
            asked = (self.root / "bundle" / name).read_text()
            self.assertIn("--version 9.8.7 --platform linux", asked)

    def test_a_runtime_without_its_licence_is_refused(self):
        self.licence.unlink()
        self.refused("the runtime's own LICENSE.txt is not in the bundle")

    def test_a_library_without_a_listed_licence_is_refused(self):
        (self.modules / "_dbm.cpython-311-x86_64-linux-gnu.so").write_text("")
        self.refused("the module _dbm contains a library whose licence, LICENSE.bdb.txt, is not listed")

    def test_a_licence_text_that_is_gone_or_changed_is_refused(self):
        texts = self.root / "licenses"
        texts.mkdir()
        for path in ep.LICENSES.iterdir():
            (texts / path.name).write_bytes(path.read_bytes())
        real, ep.LICENSES = ep.LICENSES, texts
        self.addCleanup(setattr, ep, "LICENSES", real)
        self.assertEqual(self.finish()[0], 0)
        (self.root / "bundle" / "third-party-notices.txt").unlink()
        # git on Windows checks the texts out with CRLF: they are the same texts.
        for path in ep.LICENSES.iterdir():
            (texts / path.name).write_bytes(path.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
        self.assertEqual(self.finish()[0], 0)
        (self.root / "bundle" / "third-party-notices.txt").unlink()
        (texts / "LICENSE.tcl.txt").write_text("another text")
        self.refused("licenses/LICENSE.tcl.txt is not the text of build")
        (texts / "LICENSE.tcl.txt").unlink()
        self.refused("licenses/LICENSE.tcl.txt is gone")

    def test_a_python_package_that_is_not_listed_is_refused(self):
        (self.runtime / "lib" / "python3.11" / "site-packages" / "pip-26.3.1.dist-info").mkdir(parents=True)
        self.refused("the Python package pip-26.3.1.dist-info is in the bundle and is not listed")

    def test_no_generator_is_an_error(self):
        os.environ["EDAMAME_NOTICES_GENERATOR"] = str(self.root / "nowhere.py")
        self.refused("no notices generator at")


class TheDownload(unittest.TestCase):
    """fetch, with a file:// address in place of the project's."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        release = self.root / "releases" / "download" / "20260101"
        release.mkdir(parents=True)
        (self.root / "python3").write_text("runtime")
        archive = release / "runtime.tar.gz"
        with tarfile.open(archive, "w:gz") as tar:
            tar.add(self.root / "python3", "python/bin/python3")
        self.pin = ep.load(ep.PIN)
        self.pin.update(project=self.root.as_uri(), tag="20260101")
        self.pin["archives"][LINUX] = {
            "name": archive.name,
            "sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
        }
        real, ep.PIN = ep.PIN, self.root / "pin.json"
        self.addCleanup(setattr, ep, "PIN", real)

    def fetch(self):
        ep.save(ep.PIN, self.pin)
        errors = io.StringIO()
        with contextlib.redirect_stderr(errors), contextlib.redirect_stdout(io.StringIO()):
            return ep.main(["fetch", LINUX, str(self.root / "out")]), errors.getvalue()

    def test_the_pinned_archive_is_extracted(self):
        self.assertEqual(self.fetch(), (0, ""))
        self.assertEqual([p.name for p in (self.root / "out").iterdir()], ["python"])
        self.assertEqual((self.root / "out" / "python" / "bin" / "python3").read_text(), "runtime")

    def test_another_archive_is_refused_and_not_extracted(self):
        self.pin["archives"][LINUX]["sha256"] = "0" * 64
        status, errors = self.fetch()
        self.assertEqual(status, 1)
        self.assertIn("its SHA-256 is", errors)
        self.assertEqual(list((self.root / "out").iterdir()), [])


if __name__ == "__main__":
    unittest.main()
