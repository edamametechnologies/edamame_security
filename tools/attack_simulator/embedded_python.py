#!/usr/bin/env python3
"""The Python runtime that the bundles of the Attack Simulator contain.

embedded_python.json names one build of python-build-standalone (version,
release tag, archive and SHA-256 for each platform), so two builds of one
commit contain the same runtime. The build scripts use two commands:

  embedded_python.py fetch PLATFORM DIR
      downloads the archive, checks its SHA-256 and extracts it: DIR/python.

  embedded_python.py finish PLATFORM BUNDLE VERSION
      for the assembled bundle (BUNDLE/python is the runtime): stops when a
      licence text of the runtime or of a library inside it is missing, then
      writes BUNDLE/python/python-build.json (which build this is),
      BUNDLE/third-party-notices.txt and BUNDLE/sbom.cdx.json (CycloneDX).
      The last two come from the notices generator of edamame_foundation
      (tools/notices/notices.py): EDAMAME_NOTICES_GENERATOR, or a checkout of
      that repository beside this one.

PLATFORM is the Rust-style name of the build: aarch64-apple-darwin,
x86_64-apple-darwin, x86_64-unknown-linux-gnu or x86_64-pc-windows-msvc.

A maintainer changes the build with:

  embedded_python.py pin VERSION TAG        (3.11.18 20261215)
      rewrites embedded_python.json, licenses/ and the versions in
      third_party.json from that release. It needs zstd.

third_party.json lists the runtime and its libraries for the generator. The
licence texts in licenses/ are the ones of the same release: they are in its
large "full" archives, not in the ones a bundle is made of.
"""

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path
from urllib.parse import quote

HERE = Path(__file__).resolve().parent
PIN = HERE / "embedded_python.json"
LIST = HERE / "third_party.json"
LICENSES = HERE / "licenses"
PROJECT = "https://github.com/astral-sh/python-build-standalone"
CPYTHON_CHAPTER = "cpython-incorporated-software.txt"
PLATFORMS = {
    "aarch64-apple-darwin": "macos",
    "x86_64-apple-darwin": "macos",
    "x86_64-unknown-linux-gnu": "linux",
    "x86_64-pc-windows-msvc": "windows",
}


class BuildError(Exception):
    """The bundle would be wrong. The message says what to do."""


def load(path):
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def save(path, content):
    path.write_bytes((json.dumps(content, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def text_sha256(path):
    """The digest of a text, whatever line ends the checkout gave it (git writes CRLF on Windows)."""
    return hashlib.sha256(Path(path).read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def download(url, path):
    command = ["curl", "--fail", "--silent", "--show-error", "--location", "--proto", "=https,file"]
    command += ["--retry", "5", "--connect-timeout", "20", "--max-time", "900", "--output", str(path), url]
    if subprocess.run(command).returncode != 0:
        raise BuildError(f"cannot download {url}")


def archive_url(pin, name):
    return f"{pin['project']}/releases/download/{pin['tag']}/{quote(name)}"


def fetch(platform, directory):
    pin = load(PIN)
    archive = pin["archives"][platform]
    directory = Path(directory)
    if (directory / "python").exists():
        raise BuildError(f"{directory / 'python'} exists already: give a new directory")
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / archive["name"]
    download(archive_url(pin, archive["name"]), path)
    found = sha256(path)
    if found != archive["sha256"]:
        path.unlink()
        raise BuildError(f"{archive['name']}: its SHA-256 is {found}, not {archive['sha256']}")
    with tarfile.open(path) as tar:
        # The filter keeps every member inside the directory; Python 3.8 has it
        # since 3.8.17, and the content is the one that was pinned.
        options = {"filter": "tar"} if hasattr(tarfile, "tar_filter") else {}
        tar.extractall(directory, **options)
    path.unlink()
    print(f"CPython {pin['version']}, build {pin['tag']}, for {platform}")


def applies(entry, platform):
    platforms = entry.get("when", {}).get("platforms")
    return platforms is None or PLATFORMS[platform] in platforms


def missing_licences(platform, runtime):
    """What of the runtime in a bundle has no licence text, as messages."""
    pin = load(PIN)
    problems = []
    own = [runtime / "LICENSE.txt", *sorted(runtime.glob("lib/python3*/LICENSE.txt"))]
    if not any(p.is_file() and p.stat().st_size > 1000 for p in own):
        problems.append("the runtime's own LICENSE.txt is not in the bundle")
    listed = {}
    for entry in load(LIST)["components"]:
        if applies(entry, platform):
            for name in entry["license_files"]:
                listed[Path(name).name] = entry["name"]
    for name, digest in pin["licenses"].items():
        path = LICENSES / name
        if not path.is_file():
            problems.append(f"licenses/{name} is gone")
        elif text_sha256(path) != digest:
            problems.append(f"licenses/{name} is not the text of build {pin['tag']}: run `embedded_python.py pin`")
    for module, names in pin["libraries"][platform].items():
        files = [p for p in runtime.rglob(f"{module}.*") if p.suffix in (".so", ".pyd")]
        built_in = module in pin["built_in"][platform]
        for name in names:
            if name not in listed and (files or built_in):
                problems.append(f"the module {module} contains a library whose licence, {name}, is not listed")
    for path in sorted(runtime.rglob("*.dist-info")):
        problems.append(f"the Python package {path.name} is in the bundle and is not listed")
    return problems


def generator():
    named = os.environ.get("EDAMAME_NOTICES_GENERATOR", "").strip()
    beside = HERE.parents[2] / "edamame_foundation" / "tools" / "notices" / "notices.py"
    path = Path(named) if named else beside
    if not path.is_file():
        raise BuildError(
            f"no notices generator at {path}: set EDAMAME_NOTICES_GENERATOR to tools/notices/notices.py of a "
            "checkout of https://github.com/edamametechnologies/edamame_foundation"
        )
    return path


def finish(platform, bundle, version):
    pin = load(PIN)
    bundle = Path(bundle)
    problems = missing_licences(platform, bundle / "python")
    if problems:
        raise BuildError("the bundle's licences are not complete:\n  " + "\n  ".join(problems))
    archive = pin["archives"][platform]
    save(
        bundle / "python" / "python-build.json",
        {
            "python": pin["version"],
            "project": pin["project"],
            "build": pin["tag"],
            "archive": archive["name"],
            "url": archive_url(pin, archive["name"]),
            "sha256": archive["sha256"],
        },
    )
    command = [sys.executable, "-I", "-B", str(generator()), "generate", "--product", "EDAMAME Attack Simulator"]
    command += ["--version", version, "--platform", PLATFORMS[platform], "--repository", str(HERE)]
    command += ["--notices", str(bundle / "third-party-notices.txt"), "--sbom", str(bundle / "sbom.cdx.json")]
    if PLATFORMS[platform] == "windows":
        command += ["--with", "msvc-runtime"]
    if subprocess.run(command).returncode != 0:
        raise BuildError("the notices generator failed (above)")


# ---------------------------------------------------------------------------
# For the maintainer
# ---------------------------------------------------------------------------


def bundled(extension):
    """Whether a module brings a library with it, instead of the system's."""
    links = extension["links"]
    # Tcl and Tk are marked as libraries of the system on macOS and Linux; they
    # are files of the runtime.
    return not links or any(
        not (one.get("system") or one.get("framework")) or one["name"].startswith(("tcl", "tk")) for one in links
    )


def pin(version, tag):
    minor = int(version.split(".")[1])
    content = {"version": version, "tag": tag, "project": PROJECT}
    content.update({"archives": {}, "libraries": {}, "built_in": {}, "licenses": {}})
    raw = f"https://raw.githubusercontent.com/astral-sh/python-build-standalone/{tag}/pythonbuild/downloads.json"
    texts = {}
    with tempfile.TemporaryDirectory() as directory:
        work = Path(directory)
        download(archive_url(content, "SHA256SUMS"), work / "SHA256SUMS")
        sums = dict(line.split()[::-1] for line in (work / "SHA256SUMS").read_text().splitlines())
        for platform in PLATFORMS:
            start = f"cpython-{version}+{tag}-{platform}-"
            name = start + "install_only_stripped.tar.gz"
            content["archives"][platform] = {"name": name, "sha256": sums[name]}
            full = next(n for n in sorted(sums) if n.startswith(start + "pgo") and n.endswith("-full.tar.zst"))
            download(archive_url(content, full), work / full)
            if sha256(work / full) != sums[full]:
                raise BuildError(f"{full} is not the published file")
            subprocess.run(["zstd", "-dqf", str(work / full), "-o", str(work / "full.tar")], check=True)
            libraries, built_in = {}, []
            with tarfile.open(work / "full.tar") as tar:
                build = json.load(tar.extractfile("python/PYTHON.json"))
                for module, variants in sorted(build["build_info"]["extensions"].items()):
                    for variant in variants:
                        paths = [Path(p).name for p in variant.get("license_paths") or []]
                        # zlib-ng is what later versions are built with.
                        paths = [p for p in paths if minor >= 14 or p != "LICENSE.zlib-ng.txt"]
                        if paths and bundled(variant):
                            libraries[module] = paths
                            built_in += [] if variant.get("shared_lib") else [module]
                for one in {Path(build["license_path"]).name, *(p for paths in libraries.values() for p in paths)}:
                    text = tar.extractfile(f"python/licenses/{one}").read().replace(b"\r\n", b"\n")
                    if texts.setdefault(one, text) != text:
                        raise BuildError(f"{one} differs between the platforms: keep one file for each")
            content["libraries"][platform], content["built_in"][platform] = libraries, built_in
        # The parts of CPython that come from others.
        download(f"https://raw.githubusercontent.com/python/cpython/v{version}/Doc/license.rst", work / "license.rst")
        chapter = (work / "license.rst").read_text(encoding="utf-8")
        texts[CPYTHON_CHAPTER] = chapter[chapter.index("Licenses and Acknowledgements for Incorporated") :].encode()
        download(raw, work / "downloads.json")
        sources = load(work / "downloads.json")

    listed = load(LIST)
    unlisted = set(texts)
    for entry in listed["components"]:
        unlisted -= {Path(name).name for name in entry["license_files"]}
        if entry["name"] == "CPython":
            entry["version"] = version
        elif "download" in entry:
            source = sources[entry["download"]]
            # SQLite's 3550000 is 3.55.0.0 there and 3.55.0 for everybody else.
            entry["version"] = re.sub(r"^(\d+\.\d+\.\d+)\.0$", r"\1", source.get("actual_version", source["version"]))
        else:
            print(f"check by hand: {entry['name']} {entry['version']} ({entry.get('note', '')})")
    for name in sorted(unlisted):
        texts.pop(name)
        print(f"{name} is not in third_party.json: list its library, or leave its module out of the bundles")
    shutil.rmtree(LICENSES, ignore_errors=True)
    LICENSES.mkdir()
    for name, text in sorted(texts.items()):
        text = re.sub(rb"[ \t]+\n", b"\n", text).rstrip(b"\n") + b"\n"
        (LICENSES / name).write_bytes(text)
        content["licenses"][name] = text_sha256(LICENSES / name)
    save(PIN, content)
    save(LIST, listed)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    for name, others in (("fetch", ["directory"]), ("finish", ["bundle", "version"])):
        one = commands.add_parser(name)
        one.add_argument("platform", choices=sorted(PLATFORMS))
        for other in others:
            one.add_argument(other)
    two = commands.add_parser("pin")
    two.add_argument("version")
    two.add_argument("tag")
    args = parser.parse_args(argv)
    try:
        if args.command == "fetch":
            fetch(args.platform, args.directory)
        elif args.command == "finish":
            finish(args.platform, args.bundle, args.version)
        else:
            pin(args.version, args.tag)
    except BuildError as error:
        print(f"embedded_python: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
