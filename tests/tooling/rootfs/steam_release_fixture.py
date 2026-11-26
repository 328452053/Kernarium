# SPDX-License-Identifier: GPL-2.0-or-later
"""A synthetic Git repository, build output and release for the Deckarium image tools.

The repository holds the files the release tools read (the input list, the lock,
the disk policy, the kernel descriptor, a few producer files) and nothing else.
The candidate is what `build.sh --output-dir` leaves: two synthetic EROFS images
per compression variant and the inventories the variants share.
"""

from __future__ import annotations

__import__("sys").dont_write_bytecode = True

import contextlib
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[3]
PRODUCER = ROOT / "tools/rootfs/steam-x86_64"
sys.path.insert(0, str(ROOT / "tests/tooling/android"))
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(PRODUCER))
import image_release  # noqa: E402
import patch_series  # noqa: E402
from erofs_fixture import synthetic_erofs_image  # noqa: E402

RELATIVE = "tools/rootfs/steam-x86_64"
RELEASE_ID = "20261201-x1"
DIRECTORY = f"deckarium-debian13-x86_64-4k-{RELEASE_ID}"
INPUT_LIST = """# list
input	tools/rootfs/producer.sh	shared helpers
input	tools/rootfs/steam-x86_64/build.sh	the entry point
input	tools/rootfs/steam-x86_64/sources.json	the lock
input	tools/rootfs/steam-x86_64/metadata/disk-policy.json	the disk policy
input	tools/rootfs/steam-x86_64/overlay	the overlay
input	tools/rootfs/steam-x86_64/image_release.py	publisher side
input	tools/rootfs/steam-x86_64/publish-release.py	publisher side
excluded	tools/rootfs/steam-x86_64/README.md	documentation
excluded	tools/rootfs/steam-x86_64/metadata/accepted-release.env	the acceptance record
excluded	tools/rootfs/steam-x86_64/metadata/input-paths.tsv	this list
"""
KERNEL_DESCRIPTOR = """UML_KERNEL_ARTIFACT_RELEASE_ID='order3-fix-x1'
UML_KERNEL_ARTIFACT_RELEASE='6.18.60-g0b9647f48afe'
UML_KERNEL_ARTIFACT_FINAL_TREE='aafba13c2f5cbe9e0a86d28a159d690ab6defead'
UML_KERNEL_ARTIFACT_ABI_VERSION=29
UML_KERNEL_ARTIFACT_ABI_FINGERPRINT='0x3d09b8eeee7ea3c2'
"""
DISK_POLICY = {"schema_version": 1, "data_layout": 2,
               "data_disk_gib": {"minimum": 16, "default": 32, "maximum": 2048}}
TEXT_FILES = {
    "tools/rootfs/producer.sh": "# helpers\n",
    f"{RELATIVE}/build.sh": "#!/bin/sh\n",
    f"{RELATIVE}/README.md": "docs\n",
    f"{RELATIVE}/overlay/etc/example": "one\n",
    f"{RELATIVE}/image_release.py": "# verifier\n",
    f"{RELATIVE}/publish-release.py": "# publisher\n",
}


def load_tool(name: str, file: str):
    specification = importlib.util.spec_from_file_location(name, PRODUCER / file)
    assert specification and specification.loader
    module = importlib.util.module_from_spec(specification)
    sys.modules[name] = module
    specification.loader.exec_module(module)
    return module


def git(repo: Path, *arguments: str) -> str:
    # Fixture commits are made as the caller, like the replays under test.
    return subprocess.run(["git", "-C", str(repo), *arguments], check=True, stdin=subprocess.DEVNULL,
                          capture_output=True, text=True, env=patch_series.isolated_environment()).stdout.strip()


def write(repo: Path, relative: str, text: str) -> None:
    path = repo / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def commit(repo: Path, message: str) -> None:
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", message)


def erofs(label: str, tag: bytes, *, block_bits: int = 12, algorithms: int = 1 << 3) -> bytes:
    """The head of a labelled synthetic EROFS image, with `tag` after it to tell images apart."""
    image = bytearray(synthetic_erofs_image(block_bits=block_bits, algorithms=algorithms))
    image[1024 + 64:1024 + 64 + 16] = label.encode().ljust(16, b"\0")
    return bytes(image) + tag


class Fixture:
    """A repository at a commit, a candidate built from it, and helpers that publish it."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.repo = root / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q", ".")
        write(self.repo, ".gitignore", "/.build/\n")
        write(self.repo, f"{RELATIVE}/metadata/input-paths.tsv", INPUT_LIST)
        write(self.repo, f"{RELATIVE}/metadata/accepted-release.env", image_release.render_no_release())
        write(self.repo, f"{RELATIVE}/metadata/disk-policy.json", json.dumps(DISK_POLICY, indent=2) + "\n")
        write(self.repo, image_release.KERNEL_DESCRIPTOR, KERNEL_DESCRIPTOR)
        shutil.copyfile(PRODUCER / "sources.json", self.repo / image_release.LOCK)
        for relative, text in TEXT_FILES.items():
            write(self.repo, relative, text)
        commit(self.repo, "inputs")
        self.publisher = load_tool("deckarium_publish_release", "publish-release.py")
        self.accepter = load_tool("deckarium_accept_release", "accept-release.py")
        self.stager = load_tool("deckarium_stage_system_image", "stage-system-image.py")
        self.candidate = self.make_candidate()
        self.release_root = root / "releases"

    # ---------------------------------------------------------------- candidate --

    def provenance(self) -> dict:
        lock = json.loads((self.repo / image_release.LOCK).read_text())
        rows = image_release.release_inputs.read_rows(self.repo / image_release.INPUT_LIST)
        files = git(self.repo, "ls-files").splitlines()
        sources = {path: hashlib.sha256((self.repo / path).read_bytes()).hexdigest()
                   for path in files if image_release.release_inputs.covering_row(rows, path)
                   and path.startswith(("tools/rootfs/",))}
        return {
            **lock,
            "policy_sha256": "11" * 32,
            "producer_sources": sources,
            "vulkan_runtime": {"mesa": {"release": "mesa-26.2.6", "patched_tree": "5" * 40}},
            "vulkan_runtime_receipt_sha256": "22" * 32,
            "home_mode": "overlay",
            "steam_seed": {"client": "33" * 32, "webhelper": "44" * 32, "installed_manifest": "55" * 32},
        }

    def make_candidate(self, **overrides: object) -> Path:
        """The producer's output directory for all three variants."""
        candidate = self.root / "candidate"
        shutil.rmtree(candidate, ignore_errors=True)
        for variant in image_release.VARIANTS:
            directory = candidate / "variants" / variant
            directory.mkdir(parents=True)
            (directory / "system.erofs").write_bytes(erofs("uml-steam-x86", b"system-" + variant.encode()))
            (directory / "seed.erofs").write_bytes(erofs("uml-steam-seed", b"seed-" + variant.encode()))
        common = candidate / "common"
        common.mkdir()
        provenance = {**self.provenance(), **overrides}
        (common / "provenance.json").write_text(json.dumps(provenance, indent=2) + "\n")
        (common / "builder.json").write_text(json.dumps({
            "os": "Debian GNU/Linux 13 (trixie)", "architecture": "x86_64",
            "mkfs_erofs": "mkfs.erofs 1.8.10", "mmdebstrap": "mmdebstrap 1.5.7"}) + "\n")
        (common / "packages.tsv").write_text("bash\t5.2\n")
        (common / "binaries.tsv").write_text("path\tformat\tarchitecture\nusr/bin/bash\tELF\tAMD64\n")
        (common / "licences.tsv").write_text("package\tlicence\nbash\tGPL-3+\n")
        self.sum(candidate)
        return candidate

    @staticmethod
    def sum(candidate: Path) -> None:
        """Rewrite the candidate's SHA256SUMS as the producer does."""
        lines = [f"{hashlib.sha256(path.read_bytes()).hexdigest()}  ./{path.relative_to(candidate).as_posix()}"
                 for path in sorted(candidate.rglob("*")) if path.is_file() and path.name != "SHA256SUMS"]
        (candidate / "SHA256SUMS").write_text("\n".join(lines) + "\n")

    # ------------------------------------------------------------------ release --

    def publish(self, variant: str = "zstd15-64k", release_id: str = RELEASE_ID) -> Path:
        return self.publisher.publish(self.candidate, variant, release_id, self.release_root, self.repo)

    def accept(self, release: Path) -> None:
        """Commit the descriptor that selects `release`, as the owner's acceptance does."""
        manifest = image_release.load_manifest(release)
        write(self.repo, image_release.DESCRIPTOR, image_release.render_acceptance(manifest))
        commit(self.repo, "accept")

    def install(self, release: Path) -> Path:
        return self.accepter.install(release, self.repo, self.repo / ".build/deckarium/releases",
                                     self.repo / image_release.DESCRIPTOR)

    def stage(self, output: Path | None = None) -> Path:
        output = output or self.repo / ".build/deckarium-system"
        with contextlib.redirect_stdout(io.StringIO()):
            self.stager.main(["--repository", str(self.repo), "--output", str(output)])
        return output

    def package(self, name: str = "Deckarium.app") -> Path:
        app = self.root / name
        shutil.rmtree(app, ignore_errors=True)
        shutil.copytree(self.repo / ".build/deckarium-system", app / "deckarium-system")
        return app

    def accepted(self) -> tuple[Path, Path, Path]:
        """Publish, accept, install, stage and package; the three directories."""
        release = self.publish()
        self.accept(release)
        installed = self.install(release)
        self.stage()
        return installed, self.repo / ".build/deckarium-system", self.package()
