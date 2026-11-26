#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""The Deckarium image release: manifest, schema, input list, publish, verify, accept and stage.

Each case builds a synthetic repository and build output (steam_release_fixture.py),
publishes a release from them and changes one thing.
"""

from __future__ import annotations

__import__("sys").dont_write_bytecode = True

import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import steam_release_fixture as fx  # noqa: E402
from steam_release_fixture import image_release  # noqa: E402

release_inputs = image_release.release_inputs

ROOT = fx.ROOT
PRODUCER = fx.PRODUCER


def failure(context: unittest.TestCase, needle: str):
    return context.assertRaisesRegex(SystemExit, needle)


class InputList(unittest.TestCase):
    """The tracked list that decides which files a release is a function of."""

    def setUp(self) -> None:
        self.rows = release_inputs.read_rows(ROOT / image_release.INPUT_LIST)

    def tracked(self) -> list[str]:
        listed = subprocess.run(
            ["git", "-C", str(ROOT), "ls-files", "--cached", "--others", "--exclude-standard", "-z",
             "--", "tools/rootfs/producer.sh", "tools/rootfs/steam-x86_64", "tools/rootfs/vulkan",
             "tools/video/va-v4l2", "dependencies/patches/mesa", "dependencies/patches/virglrenderer"],
            check=True, capture_output=True, text=True).stdout
        return [path for path in listed.split("\0") if path and (ROOT / path).exists()]

    def test_every_file_of_the_producer_and_its_sources_is_classified(self) -> None:
        unclassified = [path for path in self.tracked() if release_inputs.covering_row(self.rows, path) is None]
        self.assertEqual(unclassified, [], "add a row to metadata/input-paths.tsv for each")

    def test_every_listed_path_exists(self) -> None:
        for kind, path, _ in self.rows:
            with self.subTest(path=path):
                self.assertTrue((ROOT / path).exists(), f"{kind} {path}")

    def test_no_excluded_row_lies_inside_an_input_directory(self) -> None:
        # A directory's object ID covers every file below it, so an exclusion
        # there would still move the release's input trees.
        inputs = [path for kind, path, _ in self.rows if kind == "input"]
        for kind, path, _ in self.rows:
            if kind != "excluded":
                continue
            with self.subTest(path=path):
                inside = [item for item in inputs if path.startswith(item + "/")]
                self.assertEqual(inside, [])

    def test_the_release_tooling_is_listed_by_what_it_decides(self) -> None:
        by_path = {path: kind for kind, path, _ in self.rows}
        self.assertEqual(by_path[f"{fx.RELATIVE}/publish-release.py"], "input")
        self.assertEqual(by_path[f"{fx.RELATIVE}/image_release.py"], "input")
        self.assertEqual(by_path[f"{fx.RELATIVE}/accept-release.py"], "excluded")
        self.assertEqual(by_path[f"{fx.RELATIVE}/metadata/accepted-release.env"], "excluded")
        self.assertEqual(by_path[f"{fx.RELATIVE}/metadata/disk-policy.json"], "input")

    def test_the_tracked_descriptor_is_well_formed(self) -> None:
        values = image_release.read_acceptance(ROOT / image_release.DESCRIPTOR)
        if values is not None:
            self.assertEqual(set(values), image_release.ACCEPTANCE_KEYS)

    def test_the_disk_policy_matches_the_storage_stage(self) -> None:
        policy = json.loads((ROOT / image_release.DISK_POLICY).read_text())
        storage = (PRODUCER / "overlay/usr/local/libexec/kernarium-storage.py").read_text()
        self.assertIn(f"DATA_LAYOUT = {policy['data_layout']}\n", storage)
        sizes = policy["data_disk_gib"]
        self.assertLessEqual(sizes["minimum"], sizes["default"])
        self.assertLessEqual(sizes["default"], sizes["maximum"])


class Schema(unittest.TestCase):
    """The schema file and the verifier describe the same manifest."""

    def setUp(self) -> None:
        self.schema = json.loads((PRODUCER / "metadata/release-manifest.schema.json").read_text())

    def test_top_level_keys_are_the_verifiers(self) -> None:
        self.assertEqual(set(self.schema["required"]), image_release.TOP_LEVEL_KEYS)
        self.assertEqual(set(self.schema["properties"]), image_release.TOP_LEVEL_KEYS)
        self.assertFalse(self.schema["additionalProperties"])

    def test_nested_keys_are_the_verifiers(self) -> None:
        properties = self.schema["properties"]
        expected = {
            "kernel": image_release.KERNEL_KEYS, "image": image_release.IMAGE_KEYS,
            "installer": image_release.INSTALLER_KEYS, "source": image_release.SOURCE_KEYS,
            "outer": image_release.OUTER_KEYS, "producer": image_release.PRODUCER_KEYS,
        }
        for name, keys in expected.items():
            with self.subTest(section=name):
                self.assertEqual(set(properties[name]["required"]), keys)
                self.assertEqual(set(properties[name]["properties"]), keys)
        self.assertEqual(set(properties["image"]["properties"]["compression"]["required"]),
                         image_release.COMPRESSION_KEYS)
        self.assertEqual(set(properties["source"]["properties"]["guest_graphics"]["required"]),
                         image_release.GRAPHICS_KEYS)
        self.assertEqual(set(properties["producer"]["properties"]["builder"]["required"]),
                         image_release.BUILDER_KEYS)
        self.assertEqual(set(properties["inventory"]["items"]["required"]), image_release.INVENTORY_KEYS)

    def test_the_variants_and_constants_are_the_verifiers(self) -> None:
        compression = self.schema["properties"]["image"]["properties"]["compression"]["properties"]
        self.assertEqual(set(compression["variant"]["enum"]), set(image_release.VARIANTS))
        self.assertEqual(self.schema["properties"]["product_family"]["const"], image_release.PRODUCT_FAMILY)
        self.assertEqual(self.schema["properties"]["schema_version"]["const"], image_release.SCHEMA_VERSION)
        self.assertTrue(
            self.schema["properties"]["directory_name"]["pattern"].startswith("^" + image_release.DIRECTORY_PREFIX))


class ReleaseCase(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.fixture = fx.Fixture(self.root)
        self.repo = self.fixture.repo

    def manifest_of(self, release: Path) -> dict:
        return json.loads((release / "release-manifest.json").read_text())

    def rewrite(self, release: Path, change) -> None:
        manifest = self.manifest_of(release)
        change(manifest)
        (release / "release-manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")


class Publish(ReleaseCase):
    def test_a_release_is_published_and_verifies(self) -> None:
        release = self.fixture.publish()
        self.assertEqual(release.name, fx.DIRECTORY)
        manifest = image_release.verify_release(release, self.repo)
        self.assertEqual(manifest["acceptance"], "accepted")
        self.assertEqual(manifest["product_family"], image_release.PRODUCT_FAMILY)
        self.assertEqual(manifest["image"]["compression"],
                         {"algorithm": "zstd", "level": 15, "cluster_bytes": 65536, "variant": "zstd15-64k"})
        self.assertEqual(manifest["image"]["data_layout"], 2)
        lock = json.loads((self.repo / image_release.LOCK).read_text())
        self.assertEqual(manifest["installer"], {
            "manifest": lock["steam_installer_manifest"], "manifest_version": lock["steam_installer_manifest_version"],
            "package": lock["steam_installer_package"], "package_sha256": lock["steam_installer_package_sha256"],
            "member": "steamrt64/steam", "member_size": lock["steam_installer_member_size"],
            "member_sha256": lock["steam_installer_member_sha256"]})
        self.assertEqual(manifest["kernel"]["slice"], "x86_64")
        self.assertEqual(manifest["kernel"]["release_id"], "order3-fix-x1")
        self.assertEqual(manifest["source"]["guest_graphics"]["mesa_release"], "mesa-26.2.6")
        self.assertFalse(manifest["outer"]["dirty"])
        self.assertEqual(manifest["outer"]["revision"], fx.git(self.repo, "rev-parse", "HEAD"))
        self.assertEqual([entry["path"] for entry in manifest["inventory"]], sorted(image_release.PAYLOADS))
        self.assertEqual(sorted(path.relative_to(release).as_posix() for path in release.rglob("*") if path.is_file()),
                         sorted([*image_release.PAYLOADS, "release-manifest.json"]))

    def test_the_variant_selects_its_own_images_and_parameters(self) -> None:
        digests = {}
        for variant, (level, cluster) in image_release.VARIANTS.items():
            release = self.fixture.publish(variant, f"x-{variant}")
            manifest = image_release.verify_release(release, self.repo)
            self.assertEqual((manifest["image"]["compression"]["level"],
                              manifest["image"]["compression"]["cluster_bytes"]), (level, cluster))
            digests[variant] = manifest["image"]["system"]["sha256"]
        self.assertEqual(len(set(digests.values())), 3)

    def test_the_input_trees_are_this_commits(self) -> None:
        manifest = image_release.verify_release(self.fixture.publish(), self.repo)
        paths = release_inputs.input_paths(self.repo / image_release.INPUT_LIST)
        self.assertEqual(manifest["outer"]["input_trees"], release_inputs.object_ids(self.repo, paths))
        self.assertNotIn(f"{fx.RELATIVE}/README.md", manifest["outer"]["input_trees"])

    def test_an_unknown_variant_and_an_unsafe_release_id_are_refused(self) -> None:
        with failure(self, "unknown compression variant"):
            self.fixture.publish("zstd9")
        with failure(self, "release ID"):
            self.fixture.publish(release_id="Bad ID")

    def test_an_existing_release_is_not_replaced(self) -> None:
        self.fixture.publish()
        with failure(self, "already exists"):
            self.fixture.publish()

    def test_a_failed_publication_leaves_nothing_behind(self) -> None:
        (self.fixture.candidate / "variants/zstd15-64k/system.erofs").write_bytes(b"not an image" * 200)
        self.fixture.sum(self.fixture.candidate)
        with failure(self, "not an EROFS image"):
            self.fixture.publish()
        self.assertEqual(list(self.fixture.release_root.iterdir()), [])

    def test_an_input_with_an_uncommitted_change_is_refused(self) -> None:
        fx.write(self.repo, f"{fx.RELATIVE}/build.sh", "#!/bin/sh\necho changed\n")
        with failure(self, "uncommitted"):
            self.fixture.publish()

    def test_an_image_built_from_another_input_is_refused(self) -> None:
        self.fixture.candidate = self.fixture.make_candidate()
        fx.write(self.repo, f"{fx.RELATIVE}/build.sh", "#!/bin/sh\necho changed\n")
        fx.commit(self.repo, "change an input")
        with failure(self, "another .*build.sh than this commit has"):
            self.fixture.publish()

    def test_a_change_to_a_file_the_host_never_runs_needs_no_new_build(self) -> None:
        fx.write(self.repo, f"{fx.RELATIVE}/publish-release.py", "# a newer publisher\n")
        fx.commit(self.repo, "change the publisher")
        image_release.verify_release(self.fixture.publish(), self.repo)

    def test_a_change_to_an_excluded_file_needs_no_new_build(self) -> None:
        fx.write(self.repo, f"{fx.RELATIVE}/README.md", "new docs\n")
        fx.commit(self.repo, "document")
        image_release.verify_release(self.fixture.publish(), self.repo)

    def test_an_image_built_from_another_lock_is_refused(self) -> None:
        self.fixture.candidate = self.fixture.make_candidate(steam_installer_manifest_version="1")
        with failure(self, "another lock: steam_installer_manifest_version"):
            self.fixture.publish()

    def test_a_producer_source_no_row_covers_is_refused(self) -> None:
        provenance = self.fixture.provenance()
        provenance["producer_sources"]["tools/rootfs/steam-x86_64/stray.py"] = "00" * 32
        self.fixture.candidate = self.fixture.make_candidate(producer_sources=provenance["producer_sources"])
        with failure(self, "no input row covers"):
            self.fixture.publish()

    def test_a_provenance_without_the_graphics_runtime_or_the_locks_installer_is_refused(self) -> None:
        self.fixture.candidate = self.fixture.make_candidate(vulkan_runtime={})
        with failure(self, "no guest graphics runtime"):
            self.fixture.publish()
        for installer in ({"member_sha256": "00" * 32}, {}, None):
            with self.subTest(installer=installer):
                self.fixture.candidate = self.fixture.make_candidate(vulkan_runtime=self.fixture.provenance()["vulkan_runtime"],
                                                                     steam_installer=installer)
                with failure(self, "another installer than the lock pins"):
                    self.fixture.publish()

    def test_a_candidate_that_differs_from_its_checksums_is_refused(self) -> None:
        (self.fixture.candidate / "common/packages.tsv").write_text("tampered\n")
        with failure(self, "differs from its SHA256SUMS"):
            self.fixture.publish()

    def test_a_candidate_with_a_file_its_checksums_omit_is_refused(self) -> None:
        (self.fixture.candidate / "common/extra.txt").write_text("x\n")
        with failure(self, "does not list exactly"):
            self.fixture.publish()

    def test_an_image_with_the_wrong_format_is_refused(self) -> None:
        cases = (
            ("sixteen-k", 14, 1 << 3, "not on 4 KiB blocks"),
            ("raw", 12, 0, "not compressed with zstd"),
        )
        for tag, bits, algorithms, message in cases:
            with self.subTest(message=message):
                path = self.fixture.candidate / "variants/zstd15-64k/system.erofs"
                path.write_bytes(fx.erofs("uml-steam-x86", tag.encode(), block_bits=bits, algorithms=algorithms))
                self.fixture.sum(self.fixture.candidate)
                with failure(self, message):
                    self.fixture.publish()

    def test_an_image_with_the_wrong_volume_label_is_refused(self) -> None:
        path = self.fixture.candidate / "variants/zstd15-64k/system.erofs"
        path.write_bytes(fx.erofs("uml-steam-seed", b"system"))
        self.fixture.sum(self.fixture.candidate)
        with failure(self, "volume label"):
            self.fixture.publish()

    def test_the_command_line_publishes_and_verifies(self) -> None:
        result = subprocess.run(
            [sys.executable, "-B", str(PRODUCER / "publish-release.py"), "--candidate", str(self.fixture.candidate),
             "--variant", "zstd3-1m", "--release-id", "cli-1", "--release-root", str(self.fixture.release_root),
             "--repository", str(self.repo)],
            check=False, capture_output=True, text=True, stdin=subprocess.DEVNULL)
        self.assertEqual(result.returncode, 0, result.stderr)
        release = self.fixture.release_root / "deckarium-debian13-x86_64-4k-cli-1"
        verified = subprocess.run(
            [sys.executable, "-B", str(PRODUCER / "verify-release.py"), "--release", str(release),
             "--repository", str(self.repo)],
            check=False, capture_output=True, text=True, stdin=subprocess.DEVNULL)
        self.assertEqual(verified.returncode, 0, verified.stderr)
        self.assertIn("zstd3-1m", verified.stdout)


class Verify(ReleaseCase):
    def setUp(self) -> None:
        super().setUp()
        self.release = self.fixture.publish()

    def test_a_release_for_another_tree_fails_after_an_input_changes(self) -> None:
        fx.write(self.repo, f"{fx.RELATIVE}/overlay/etc/example", "two\n")
        fx.commit(self.repo, "change the overlay")
        with failure(self, "input trees|identity differs"):
            image_release.verify_release(self.release, self.repo)

    def test_a_release_for_another_lock_fails(self) -> None:
        lock = self.repo / image_release.LOCK
        lock.write_text(lock.read_text().replace("trixie", "trixie "))
        fx.commit(self.repo, "change the lock")
        with failure(self, "identity differs from tracked"):
            image_release.verify_release(self.release, self.repo)

    def test_a_release_for_another_kernel_fails(self) -> None:
        fx.write(self.repo, image_release.KERNEL_DESCRIPTOR,
                 fx.KERNEL_DESCRIPTOR.replace("29", "30"))
        fx.commit(self.repo, "another kernel")
        with failure(self, "kernel identity differs"):
            image_release.verify_release(self.release, self.repo)

    def test_a_release_for_another_data_layout_fails(self) -> None:
        fx.write(self.repo, f"{fx.RELATIVE}/metadata/disk-policy.json",
                 json.dumps({**fx.DISK_POLICY, "data_layout": 3}) + "\n")
        fx.commit(self.repo, "layout 3")
        with failure(self, "image identity differs"):
            image_release.verify_release(self.release, self.repo)

    def test_the_directory_must_carry_the_manifests_name(self) -> None:
        moved = self.release.with_name("deckarium-debian13-x86_64-4k-other")
        self.release.rename(moved)
        with failure(self, "basename differs"):
            image_release.verify_release(moved, self.repo)

    def test_an_extra_or_missing_file_fails(self) -> None:
        (self.release / "guest/extra").write_text("x")
        with failure(self, "file set differs"):
            image_release.verify_release(self.release, self.repo)
        (self.release / "guest/extra").unlink()
        (self.release / "inventory/packages.tsv").unlink()
        with failure(self, "file set differs"):
            image_release.verify_release(self.release, self.repo)

    def test_a_symlinked_payload_fails(self) -> None:
        target = self.release / "inventory/packages.tsv"
        data = target.read_bytes()
        target.unlink()
        (self.root / "elsewhere").write_bytes(data)
        target.symlink_to(self.root / "elsewhere")
        with failure(self, "unsafe release payload"):
            image_release.verify_release(self.release, self.repo)

    def test_an_image_changed_after_publication_fails(self) -> None:
        with (self.release / "guest/system.erofs").open("r+b") as stream:
            stream.seek(-1, 2)
            stream.write(b"!")
        with failure(self, "does not match the digest"):
            image_release.verify_release(self.release, self.repo)

    def test_a_size_that_differs_from_the_inventory_fails(self) -> None:
        with (self.release / "inventory/packages.tsv").open("ab") as stream:
            stream.write(b"more\n")
        with failure(self, "size differs"):
            image_release.verify_release(self.release, self.repo)

    def test_a_disk_policy_that_differs_from_the_manifest_fails(self) -> None:
        policy = self.release / "guest/disk-policy.json"
        policy.write_text(json.dumps({**fx.DISK_POLICY, "data_layout": 1}))
        self.rewrite(self.release, lambda manifest: [
            entry.update(size=policy.stat().st_size)
            for entry in manifest["inventory"] if entry["path"] == "guest/disk-policy.json"])
        with failure(self, "data layout differs"):
            image_release.verify_release(self.release, self.repo)

    def test_manifest_fields_are_checked(self) -> None:
        cases = {
            "an unaccepted manifest": (lambda m: m.update(acceptance="candidate"), "not marked accepted"),
            "another family": (lambda m: m.update(product_family="other"), "product family"),
            "a dirty outer tree": (lambda m: m["outer"].update(dirty=True), "dirty"),
            "a 16 KiB kernel": (lambda m: m["kernel"].update(page_size=16384), "page size"),
            "another kernel slice": (lambda m: m["kernel"].update(slice="arm64"), "x86_64 slice"),
            "another variant": (lambda m: m["image"]["compression"].update(variant="zstd1"), "variant"),
            "parameters of another variant": (lambda m: m["image"]["compression"].update(level=3), "parameters"),
            "another installer member": (lambda m: m["installer"].update(member="steamrt32/steam"), "native client"),
            "a short installer digest": (lambda m: m["installer"].update(member_sha256="ab"), "64 lowercase hexadecimal"),
            "an installer the provenance does not carry": (
                lambda m: m["installer"].update(member_sha256="ab" * 32), "another installer"),
            "an image section from the earlier schema": (lambda m: m["image"].update(home_mode="overlay"), "keys differ"),
            "a seed section from the earlier schema": (lambda m: m.update(seed={}), "keys differ"),
            "an unknown key": (lambda m: m.update(extra=1), "keys differ"),
            "a builder path": (lambda m: m["producer"]["builder"].update(os="Linux /opt/tool/x"), "absolute"),
            "an arm64 builder": (lambda m: m["producer"]["builder"].update(architecture="aarch64"), "x86_64 builder"),
            "a short digest": (lambda m: m["image"]["system"].update(sha256="ab"), "SHA-256"),
            "a bad snapshot": (lambda m: m["source"].update(debian_snapshot="yesterday"), "snapshot timestamp"),
            "another directory name": (lambda m: m.update(directory_name="x"), "directory name"),
            "an undeclared payload": (lambda m: m["inventory"].append(
                {"path": "guest/other", "role": "r", "format": "f", "size": 1}), "undeclared"),
            "an empty input tree list": (lambda m: m["outer"].update(input_trees={}), "input_trees"),
        }
        pristine = (self.release / "release-manifest.json").read_text()
        for name, (change, message) in cases.items():
            with self.subTest(name):
                (self.release / "release-manifest.json").write_text(pristine)
                self.rewrite(self.release, change)
                with failure(self, message):
                    image_release.verify_release(self.release, self.repo)

    def test_a_repeated_key_in_the_manifest_is_refused(self) -> None:
        text = (self.release / "release-manifest.json").read_text()
        (self.release / "release-manifest.json").write_text(text.replace('"acceptance"', '"acceptance": "x", "acceptance"', 1))
        with failure(self, "repeats the key"):
            image_release.verify_release(self.release, self.repo)

    def test_a_manifest_that_is_a_link_or_too_large_is_refused(self) -> None:
        manifest = self.release / "release-manifest.json"
        data = manifest.read_bytes()
        manifest.write_bytes(data + b" " * (image_release.MAX_MANIFEST + 1))
        with failure(self, "larger than"):
            image_release.verify_release(self.release, self.repo)
        manifest.unlink()
        (self.root / "m.json").write_bytes(data)
        manifest.symlink_to(self.root / "m.json")
        with failure(self, "missing or unsafe"):
            image_release.verify_release(self.release, self.repo)

    def test_a_relative_release_path_is_refused(self) -> None:
        with failure(self, "absolute"):
            image_release.verify_release(Path("relative"), self.repo)


class Acceptance(ReleaseCase):
    def setUp(self) -> None:
        super().setUp()
        self.release = self.fixture.publish()

    def test_the_rendered_descriptor_round_trips(self) -> None:
        manifest = image_release.load_manifest(self.release)
        text = image_release.render_acceptance(manifest)
        path = self.root / "accepted-release.env"
        path.write_text(text)
        values = image_release.read_acceptance(path)
        self.assertEqual(values, image_release.acceptance_values(manifest))
        self.assertEqual(release_inputs.parse_trees(values["DECKARIUM_IMAGE_ACCEPTED_INPUT_TREES"]),
                         manifest["outer"]["input_trees"])
        image_release.verify_release(self.release, self.repo, descriptor=path)

    def test_a_descriptor_that_names_nothing_accepts_nothing(self) -> None:
        path = self.root / "none.env"
        path.write_text(image_release.render_no_release())
        self.assertIsNone(image_release.read_acceptance(path))
        with failure(self, "no release is accepted"):
            image_release.verify_release(self.release, self.repo, descriptor=path)

    def test_malformed_descriptors_are_refused(self) -> None:
        text = image_release.render_acceptance(image_release.load_manifest(self.release))
        cases = {
            "another schema": (text.replace("SCHEMA=2", "SCHEMA=3"), "schema"),
            "a missing key": (text.replace("DECKARIUM_IMAGE_ACCEPTED_PAGE_SIZE=4096\n", ""), "keys differ"),
            "a key beside an empty release": (
                "DECKARIUM_IMAGE_ACCEPTED_SCHEMA=2\nDECKARIUM_IMAGE_ACCEPTED_RELEASE_ID=''\n"
                "DECKARIUM_IMAGE_ACCEPTED_PAGE_SIZE=4096\n", "carries other fields"),
        }
        for name, (content, message) in cases.items():
            with self.subTest(name):
                path = self.root / "bad.env"
                path.write_text(content)
                with failure(self, message):
                    image_release.read_acceptance(path)

    def test_each_descriptor_field_binds_the_release(self) -> None:
        manifest = image_release.load_manifest(self.release)
        for key, value in image_release.acceptance_values(manifest).items():
            with self.subTest(key=key):
                altered = dict(image_release.acceptance_values(manifest))
                altered[key] = "0" if value != "0" else "1"
                with failure(self, key):
                    image_release.verify_acceptance(manifest, altered)

    def test_print_acceptance_checks_and_prints_only_the_descriptor(self) -> None:
        result = subprocess.run(
            [sys.executable, "-B", str(PRODUCER / "accept-release.py"), "--source", str(self.release),
             "--print-acceptance", "--repository", str(self.repo)],
            check=False, capture_output=True, text=True, stdin=subprocess.DEVNULL)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, image_release.render_acceptance(image_release.load_manifest(self.release)))
        self.assertFalse((self.repo / ".build/deckarium/releases").exists())

    def test_a_remote_source_is_refused(self) -> None:
        for source in ("https://example.invalid/release", "host:/release", "user@host/release", "relative"):
            with self.subTest(source=source):
                result = subprocess.run(
                    [sys.executable, "-B", str(PRODUCER / "accept-release.py"), "--source", source,
                     "--print-acceptance", "--repository", str(self.repo)],
                    check=False, capture_output=True, text=True, stdin=subprocess.DEVNULL)
                self.assertNotEqual(result.returncode, 0)

    def test_install_needs_a_descriptor_that_names_the_release(self) -> None:
        with failure(self, "no release is accepted"):
            self.fixture.install(self.release)
        other = self.fixture.publish("zstd3-1m", "other-1")
        self.fixture.accept(other)
        with failure(self, "RELEASE_ID"):
            self.fixture.install(self.release)

    def test_install_copies_the_declared_files_once(self) -> None:
        self.fixture.accept(self.release)
        installed = self.fixture.install(self.release)
        self.assertEqual(installed, self.repo / ".build/deckarium/releases" / fx.DIRECTORY)
        image_release.verify_release(installed, self.repo, descriptor=self.repo / image_release.DESCRIPTOR)
        with failure(self, "already installed"):
            self.fixture.install(self.release)

    def test_install_refuses_a_release_changed_since_acceptance(self) -> None:
        self.fixture.accept(self.release)
        with (self.release / "guest/system.erofs").open("r+b") as stream:
            stream.seek(-1, 2)
            stream.write(b"!")
        with failure(self, "does not match the digest"):
            self.fixture.install(self.release)
        self.assertEqual(list((self.repo / ".build/deckarium/releases").glob(".*")), [])


class Stage(ReleaseCase):
    def test_the_accepted_release_is_staged_as_the_installed_one(self) -> None:
        installed, staged, _ = self.fixture.accepted()
        self.assertEqual(sorted(path.relative_to(staged).as_posix() for path in staged.rglob("*") if path.is_file()),
                         sorted(image_release.STAGED_FILES))
        for relative in image_release.STAGED_FILES:
            self.assertEqual((staged / relative).read_bytes(), (installed / relative).read_bytes())
        image_release.verify_staged(staged, installed)

    def test_nothing_accepted_stages_nothing(self) -> None:
        with failure(self, "no Deckarium image release is accepted"):
            self.fixture.stage()

    def test_an_accepted_release_that_is_not_installed_is_refused(self) -> None:
        self.fixture.accept(self.fixture.publish())
        with failure(self, "not installed"):
            self.fixture.stage()

    def test_a_published_candidate_can_be_staged_and_is_said_to_be_unaccepted(self) -> None:
        release = self.fixture.publish()
        result = subprocess.run(
            [sys.executable, "-B", str(PRODUCER / "stage-system-image.py"), "--release", str(release),
             "--repository", str(self.repo), "--output", str(self.root / "staged")],
            check=False, capture_output=True, text=True, stdin=subprocess.DEVNULL)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("not accepted", result.stdout)
        image_release.verify_staged(self.root / "staged", release)

    def test_staging_replaces_the_previous_output(self) -> None:
        self.fixture.accepted()
        output = self.repo / ".build/deckarium-system"
        (output / "stale").write_text("x")
        self.fixture.stage()
        self.assertFalse((output / "stale").exists())
        self.assertEqual(sorted(path.name for path in output.parent.iterdir() if path.name.startswith(".")), [])

    def test_a_tampered_staged_file_fails_verification(self) -> None:
        installed, staged, _ = self.fixture.accepted()
        with (staged / "guest/system.erofs").open("r+b") as stream:
            stream.seek(-1, 2)
            stream.write(b"!")
        with failure(self, "does not match the digest"):
            image_release.verify_staged(staged)
        shutil.copyfile(installed / "guest/system.erofs", staged / "guest/system.erofs")
        (staged / "guest/disk-policy.json").write_text('{"data_layout": 2}\n')
        with failure(self, "differs in size|is not the release"):
            image_release.verify_staged(staged, installed)

    def test_an_extra_staged_file_fails_verification(self) -> None:
        _, staged, _ = self.fixture.accepted()
        (staged / "guest/extra").write_text("x")
        with failure(self, "files differ"):
            image_release.verify_staged(staged)


if __name__ == "__main__":
    unittest.main()
