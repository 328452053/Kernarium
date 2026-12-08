#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Generate or check Deckarium's acknowledgements from the runtime and accepted image."""

from __future__ import annotations

__import__("sys").dont_write_bytecode = True

import argparse
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import sys
import tarfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "Andarium/scripts"))
sys.path.insert(0, str(ROOT / "tools/rootfs/steam-x86_64"))
import acknowledgements as ack  # noqa: E402
import image_release  # noqa: E402

RESOURCE = "Deckarium/Deckarium/Shared/Acknowledgements.json"
PROJECT = "Deckarium/Deckarium.xcodeproj/project.xcproj"
PLATFORMS = "dependencies/platforms"
HOST_CONTRACTS = (
    "ios-device-gpu-vulkan-arm64.tsv", "ios-device-network-arm64.tsv",
    "ios-simulator-gpu-software-arm64.tsv", "ios-simulator-network-arm64.tsv",
)
X86_CONTRACTS = {"ios": "ios-device-x86-arm64.tsv", "ios-simulator": "ios-simulator-x86-arm64.tsv"}
LLVM_ARCHIVES = "dependencies/llvm/archives.tsv"
INVENTORY = "inventory/licences.tsv"
PACKAGES = "inventory/packages.tsv"
LICENCE_NAMES = "scripts/deckarium-image-licence-names.tsv"
HOST_DIGEST = "scripts/deckarium-acknowledgements-host.sha256"
BOOT_BASE_DESCRIPTOR = "tools/rootfs/boot-ramdisk/accepted-x86_64.env"
BOOT_BASE_DIGEST = "boot_base_descriptor_sha256"
BOOT_BASE_PENDING = ("the accepted x86-64 boot ramdisk has no licence inventory or texts "
                     "bound to its descriptor (BusyBox, e2fsprogs and musl)")
INSTALLED = ".build/deckarium/releases"
IMAGE_PROJECT = "steam-system-image"
IMAGE_DIGEST = "image_licences_sha256"
RUNTIME_DIGESTS = "x86_notices_sha256"
LLVM_DIGEST = "llvm_archive_sha256"
NOTICE_DIR = "share/uml-dependencies/licenses/"
SOFTFLOAT = "include/SoftFloat-3e/softfloat.h"
FEX = NOTICE_DIR + "fex/LICENSE"
CEPHES = NOTICE_DIR + "fex/cephes-LICENSE"

# These are the row identifiers for the non-dpkg outputs of build.sh. The
# Deckarium files row covers the overlay and Deckarium's own built programs.
# The Vulkan importer installs its own Mesa and Vulkan Loader outside dpkg.
REQUIRED_IMAGE_ROWS = ("deckarium-image-files", "steam-client-installer", "mesa", "vulkan-loader")
DEVICE_FRAMEWORK = "KosmicKrisp"
SIMULATOR_FRAMEWORK = "Lavapipe"

# The prefix manifests select and authenticate each text. This catalog gives
# the fields that schema 1 displays alongside that text.
RUNTIME_NOTICES = {
    FEX:
        ("fex", "FEX", "Ryan Houdek and FEX contributors", "MIT", "MIT", "fex"),
    CEPHES:
        ("cephes", "Cephes", "Stephen L. Moshier", "BSD", "NOASSERTION", "fex"),
    NOTICE_DIR + "fex/vixl-LICENSE":
        ("vixl", "VIXL", "VIXL authors", "BSD 3-Clause", "BSD-3-Clause", "fex"),
    NOTICE_DIR + "fmt/LICENSE":
        ("fmt", "fmt", "Victor Zverovich and {fmt} contributors", "MIT", "MIT", "fmt"),
    NOTICE_DIR + "unordered-dense/LICENSE":
        ("unordered-dense", "unordered_dense", "Martin Leitner-Ankerl", "MIT", "MIT", "unordered-dense"),
    NOTICE_DIR + "xxhash/LICENSE":
        ("xxhash", "xxHash", "Yann Collet", "BSD 2-Clause", "BSD-2-Clause", "xxhash"),
    SOFTFLOAT:
        ("softfloat", "Berkeley SoftFloat 3e", "The Regents of the University of California",
         "BSD 3-Clause", "BSD-3-Clause", "fex"),
}


def component_contracts(repo: Path) -> tuple[set[str], set[str]]:
    return (ack.embedded_frameworks(repo / PROJECT),
            ack.device_components(repo / PLATFORMS, (*HOST_CONTRACTS, *X86_CONTRACTS.values())))


def x86_notice_digests(repo: Path) -> dict[str, dict[str, str]]:
    found = {}
    for platform, contract in X86_CONTRACTS.items():
        rows = (repo / PLATFORMS / contract).read_text(encoding="utf-8").splitlines()
        digests = dict(line.removeprefix("sha256:").split("\t", 1) for line in rows
                       if line.startswith("sha256:" + NOTICE_DIR))
        # SoftFloat's pinned header carries its notice inline.
        for line in rows:
            if line.startswith(f"sha256:{SOFTFLOAT}\t"):
                digests[SOFTFLOAT] = line.split("\t", 1)[1]
        absent = set(digests) - RUNTIME_NOTICES.keys()
        if not digests or SOFTFLOAT not in digests or absent:
            raise ack.Problem(f"{contract}: unaccounted runtime notices {sorted(absent)} or missing pins")
        found[platform] = dict(sorted(digests.items()))
    return found


def leading_comment(text: str) -> str:
    # Keep the entire original copyright and licence comment byte for byte.
    before, end, _ = text.partition("*/")
    if not end or not before.lstrip().startswith("/*"):
        raise ack.Problem("source has no leading notice comment")
    return before + end


def private_route(header: str) -> bool:
    if re.search(r"\b[\w-]+\.local\b", header, re.I):
        return True
    for address in re.findall(r"\b(?:[0-9]{1,3}\.){3}[0-9]{1,3}\b", header):
        try:
            if ipaddress.IPv4Address(address).is_private:
                return True
        except ipaddress.AddressValueError:
            continue
    return False


def x86_notice_text(relative: str, text: str) -> str:
    if relative == SOFTFLOAT:
        return leading_comment(text)
    if relative != CEPHES:
        return text
    # Folded Received fields contain routing metadata. Preserve the rest of
    # the transcript, including the author, reply and quoted request.
    introduction, marker, message = text.partition("E-mail snippit from torch-cephes source:")
    blank_lines = re.match(r"(?:\r?\n)+", message)
    if not marker or not blank_lines:
        raise ack.Problem("Cephes notice has no mail transcript")
    before = message[:blank_lines.end()]
    headers, separator, body = re.split(r"(\r?\n\r?\n)", message[blank_lines.end():], maxsplit=1)
    fields = re.split(r"(?<=\n)(?=[^ \t\r\n])", headers + separator)
    kept = [field for field in fields
            if not (field.startswith("Received:") and private_route(field))]
    return introduction + marker + before + "".join(kept) + body


def x86_projects(digests: dict[str, dict[str, str]], prefixes: dict[str, Path]) -> list[dict]:
    projects = {}
    for platform, files in digests.items():
        for relative, digest in files.items():
            data = (prefixes[platform] / relative).read_bytes()
            if hashlib.sha256(data).hexdigest() != digest:
                raise ack.Problem(f"{platform}: {relative} differs from its pinned notice digest")
            identifier, name, copyright, licence, spdx, component = RUNTIME_NOTICES[relative]
            notice = [{"text": x86_notice_text(relative, data.decode("utf-8"))}]
            entry = projects.setdefault(identifier, ack.project_entry(
                id=identifier, group="libraries", name=name, copyright=copyright,
                license=licence, spdx=spdx, components=[component], texts=notice,
            ))
            if entry["texts"] != notice:
                raise ack.Problem(f"{identifier}: iOS prefixes carry different notices for {relative}")
            if relative not in digests["ios-simulator"]:
                entry["requires_framework"] = DEVICE_FRAMEWORK
            elif relative not in digests["ios"]:
                entry["requires_framework"] = SIMULATOR_FRAMEWORK
    return list(projects.values())


def llvm_archive(repo: Path) -> tuple[str, str]:
    rows = (repo / LLVM_ARCHIVES).read_text(encoding="utf-8").splitlines()
    [(name, _, digest)] = [row.split("\t") for row in rows
                           if row and not row.startswith(("#", "name\t"))]
    return name, digest


def llvm_project(repo: Path, archive: Path | None) -> dict:
    name, digest = llvm_archive(repo)
    path = archive or repo / ".build/dependency-cache/archives" / f"{digest}-{name}"
    if image_release.sha256_file(path) != digest:
        raise ack.Problem("LLVM archive differs from the Simulator graphics dependency pin")
    member = f"{name.removesuffix('.tar.xz')}/llvm/LICENSE.TXT"
    with tarfile.open(path, "r:xz") as source:
        with source.extractfile(member) as contents:
            text = contents.read().decode("utf-8")
    return ack.project_entry(
        id="llvm", group="graphics", name="LLVM", copyright="LLVM contributors",
        license="Apache License 2.0 with LLVM exceptions", spdx="Apache-2.0 WITH LLVM-exception",
        requires_framework=SIMULATOR_FRAMEWORK, texts=[{"text": text}],
    )


def authenticated_payload(manifest: dict, directory: Path, relative: str) -> tuple[str, str]:
    data = (directory / relative).read_bytes()
    record = next(entry for entry in manifest["inventory"] if entry["path"] == relative)
    digest = hashlib.sha256(data).hexdigest()
    if digest != record["sha256"] or len(data) != record["size"]:
        raise ack.Problem(f"{relative} differs from the accepted Deckarium manifest")
    return data.decode("utf-8"), digest


def licence_names(repo: Path) -> tuple[set[str], set[str]]:
    names: set[str] = set()
    exceptions: set[str] = set()
    for line in (repo / LICENCE_NAMES).read_text(encoding="utf-8").splitlines():
        if line and not line.startswith(("#", "kind\t")):
            kind, name = line.split("\t")
            {"licence": names, "exception": exceptions}[kind].add(name.lower())
    return names, exceptions


def named_licence(expression: str, licences: set[str], exceptions: set[str]) -> bool:
    """Recognise licence names and SPDX-style AND, OR, WITH and grouping."""
    tokens = re.findall(r"[()]|[^\s()]+", expression)
    depth = 0
    want_term = True
    may_except = False
    index = 0
    while index < len(tokens):
        token = tokens[index]
        index += 1
        if want_term:
            if token == "(":
                depth += 1
            elif token.lower().removesuffix("+") in licences:
                want_term = False
                may_except = True
            else:
                return False
        elif token in {"AND", "OR"}:
            want_term = True
            may_except = False
        elif token == ")" and depth:
            depth -= 1
            may_except = False
        elif token == "WITH" and may_except and index < len(tokens) and tokens[index].lower() in exceptions:
            index += 1
            may_except = False
        else:
            return False
    return depth == 0 and not want_term


def package_key(package: str) -> str:
    # This image producer refuses foreign dpkg architectures. dpkg-query uses
    # binary:Package in packages.tsv, which can append :amd64 for Multi-Arch.
    name = package.removesuffix(":amd64")
    if not re.fullmatch(r"[a-z0-9][a-z0-9+.-]*", name):
        raise ack.Problem(f"invalid x86-64 package name {package!r}")
    return name


def installed_packages(text: str) -> dict[str, str]:
    packages: dict[str, str] = {}
    for number, row in enumerate(text.splitlines(), 1):
        fields = row.split("\t")
        if len(fields) != 2 or not fields[1]:
            raise ack.Problem(f"{PACKAGES}:{number}: expected a package and version")
        name = package_key(fields[0])
        if name in packages:
            raise ack.Problem(f"{PACKAGES}:{number}: duplicate package {name}")
        packages[name] = fields[1]
    return packages


def read_inventory(repo: Path, manifest: dict, location: Path) -> tuple[dict, str, list[str]]:
    contents, digest = authenticated_payload(manifest, location, INVENTORY)
    packages = installed_packages(authenticated_payload(manifest, location, PACKAGES)[0])
    licences, exceptions = licence_names(repo)
    lines = contents.splitlines()
    if not lines or lines[0] != "package\tversion\tlicences":
        raise ack.Problem(f"{INVENTORY} has no package, version and licences header")
    seen: set[str] = set()
    notices = []
    problems = []
    for number, row in enumerate(lines[1:], 2):
        fields = row.split("\t")
        if len(fields) != 3 or not fields[1]:
            raise ack.Problem(f"{INVENTORY}:{number}: expected a package, version and licences")
        package, version, names = fields
        name = package_key(package)
        if name in seen:
            raise ack.Problem(f"{INVENTORY}:{number}: duplicate package {name}")
        seen.add(name)
        expected = packages.get(name)
        if expected is not None and version != expected:
            problems.append(f"{package} {version}: licence row version differs from installed {expected}")
            continue
        if expected is None and name not in REQUIRED_IMAGE_ROWS:
            problems.append(f"{package} {version}: licence row has no installed package or image component")
            continue
        tokens = [token.strip() for token in names.split(";")]
        named = [token for token in tokens if named_licence(token, licences, exceptions)
                 or (name == "steam-client-installer" and token == "proprietary")]
        if len(named) != len(tokens):
            problems.append(f"{package} {version}: unnamed licence in {INVENTORY}: {names or '(empty)'}")
        if named:
            notices.append({"title": f"{package} {version}", "text": "; ".join(named)})
    missing = [f"{package}: missing licence row in {INVENTORY}"
               for package in sorted((set(packages) | set(REQUIRED_IMAGE_ROWS)) - seen)]
    # The inventory declares names and versions. Its package notices have no
    # shared copyright holder or canonical text in the current image contract.
    project = ack.project_entry(
        id=IMAGE_PROJECT, group="system", name="Deckarium system image",
        copyright="", license="Package licences", spdx="NOASSERTION",
        texts=sorted(notices, key=lambda notice: notice["title"]),
    )
    return project, digest, [*missing, *problems]


def accepted_inventory(repo: Path, directory: Path | None) -> tuple[dict, str, list[str]]:
    values = image_release.read_acceptance(repo / image_release.DESCRIPTOR)
    if values is None:
        raise ack.Problem("no Deckarium image release is accepted")
    directory = directory or repo / INSTALLED / values[image_release.PREFIX + "DIRECTORY_NAME"]
    manifest = image_release.load_manifest(directory)
    image_release.verify_acceptance(manifest, values, manifest.sha256)
    return read_inventory(repo, manifest, directory)


def host_notice_digest(document: dict) -> str:
    """Identity of the rendered host entries, including their visibility and shared texts."""
    payload = {key: document[key] for key in ("schema", "groups", "licenses")}
    payload["projects"] = [project for project in document["projects"] if project["id"] != IMAGE_PROJECT]
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def generated_from(repo: Path, digest: str) -> dict:
    return {IMAGE_DIGEST: digest, RUNTIME_DIGESTS: x86_notice_digests(repo),
            LLVM_DIGEST: llvm_archive(repo)[1], BOOT_BASE_DIGEST: image_release.sha256_file(repo / BOOT_BASE_DESCRIPTOR)}


def check_document(repo: Path, document: dict, image: dict, digest: str) -> list[str]:
    frameworks, components = component_contracts(repo)
    projects = document["projects"]
    image_entries = [project for project in projects if project["id"] == IMAGE_PROJECT]
    host = {**document, "projects": [project for project in projects if project["id"] != IMAGE_PROJECT]}
    problems = ack.check_document(
        host, frameworks, components, {}, digest_key=IMAGE_DIGEST,
        digest_source=f"the accepted image's {INVENTORY}",
    )
    if image_entries != [image]:
        problems.append(f"{IMAGE_PROJECT}: expected exactly the notices from the accepted {INVENTORY}")
    if document.get(ack.GENERATED_FROM) != generated_from(repo, digest):
        problems.append("the acknowledgements were generated from different image or runtime inputs")
    if host_notice_digest(document) != (repo / HOST_DIGEST).read_text(encoding="ascii").strip():
        problems.append("the rendered host notices differ from the verified host notice digest")
    return problems


def graphics_notices(texts: ack.Texts) -> dict[str, list[dict]]:
    mesa = texts.raw("mesa", "docs/license.rst").decode("utf-8")
    core = leading_comment(texts.raw("mesa", "src/mesa/main/context.c").decode("utf-8"))
    venus = leading_comment(texts.raw("venus-protocol", "templates/common.h").decode("utf-8"))
    xml = texts.raw("venus-protocol", "xmls/VK_MESA_venus_protocol.xml").decode("utf-8")
    _, start, section = xml.partition("<comment>")
    notice, end, _ = section.partition("</comment>")
    if not start or not end:
        raise ack.Problem("Venus protocol registry has no notice comment")
    return {"mesa": [{"text": mesa}, {"text": core}],
            "venus-protocol": [{"text": venus}, {"text": notice}]}


def generate(repo: Path, texts: ack.Texts, image: dict, digest: str,
             prefixes: dict[str, Path], archive: Path | None) -> dict:
    frameworks, _ = component_contracts(repo)
    kernels = sorted(name for name in frameworks if re.fullmatch(r"KRuntime_X86_64_[\d_]+4K", name))
    if len(kernels) != 1:
        raise ack.Problem("the Deckarium project must reference one x86-64 kernel runtime")
    host = ack.host_projects(texts, graphics_notices=graphics_notices(texts))
    for project in host:
        if project["id"] == "mesa":
            project["frameworks"].append(SIMULATOR_FRAMEWORK)
    provenance = generated_from(repo, digest)
    table = [ack.linux_project(kernels[0]), image, *host, llvm_project(repo, archive),
             *x86_projects(provenance[RUNTIME_DIGESTS], prefixes)]
    return ack.build_document(table, ack.runtime_licenses(texts, verbatim=True), provenance)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--verify", action="store_true", help="check all inputs and compare generated bytes")
    mode.add_argument("--verify-resource", action="store_true", help="compare generated bytes while inputs are pending")
    mode.add_argument("--print-host-digest", action="store_true", help="print the digest from verified host sources")
    mode.add_argument("--coverage", action="store_true", help="check archive readiness without source trees")
    mode.add_argument("--check-image", action="store_true", help="check just the accepted image inventory")
    parser.add_argument("--image-release", type=Path, help="accepted image directory")
    parser.add_argument("--source-root", type=Path, default=Path(
        os.environ.get("UML_DEPENDENCY_SOURCE_ROOT", ROOT / "external/sources")))
    parser.add_argument("--kernel-source", type=Path)
    parser.add_argument("--device-prefix", type=Path, default=ROOT / ".build/dependencies/ios-device-arm64/x86")
    parser.add_argument("--simulator-prefix", type=Path, default=ROOT / ".build/dependencies/ios-simulator-arm64/x86")
    parser.add_argument("--llvm-archive", type=Path)
    parser.add_argument("--resource", type=Path, default=ROOT / RESOURCE, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    try:
        image, digest, pending = accepted_inventory(ROOT, args.image_release)
        for line in pending:
            print(f"deckarium_acknowledgements.py: {line}", file=sys.stderr)
        if args.check_image:
            return int(bool(pending))
        if args.coverage:
            document = json.loads(args.resource.read_bytes())
        else:
            pins = json.loads((ROOT / ack.SOURCE_DIGESTS).read_bytes())
            texts = ack.Texts(args.source_root, args.kernel_source or ack.kernel_source_from(ROOT), pins)
            prefixes = {"ios": args.device_prefix, "ios-simulator": args.simulator_prefix}
            document = generate(ROOT, texts, image, digest, prefixes, args.llvm_archive)
        if args.print_host_digest:
            print(host_notice_digest(document))
            return 0
        print(f"deckarium_acknowledgements.py: {BOOT_BASE_PENDING}", file=sys.stderr)
        problems = check_document(ROOT, document, image, digest)
        for line in problems:
            print(f"deckarium_acknowledgements.py: {line}", file=sys.stderr)
        if problems:
            return 1
        if args.coverage:
            return 1  # The accepted boot base has no descriptor-bound licences.
        rendered = ack.render(document).encode("utf-8")
        if args.verify or args.verify_resource:
            if args.resource.read_bytes() != rendered:
                print("deckarium_acknowledgements.py: resource is out of date", file=sys.stderr)
                return 1
            print("Deckarium acknowledgements match the bytes generated from the accepted inputs")
            return int(args.verify)  # Strict verification also requires the boot-base notices.
        args.resource.write_bytes(rendered)
        print(f"Generated {len(document['projects'])} projects and {len(image['texts'])} image inventory notices"
              f" ({len(pending)} pending image licence rows)")
    except (ack.Problem, OSError, ValueError, TypeError, KeyError, AttributeError,
            SystemExit, tarfile.TarError) as error:
        print(f"deckarium_acknowledgements.py: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
