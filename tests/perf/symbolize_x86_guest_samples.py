#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Rank the files of an image by their share of an x86-64 guest profile.

The profile comes from the x86-64 gadget engine's guest sampler
(DARWIN_UML_X86_GUEST_SAMPLES, darwin/cpu/x86_64/gadgets/guest_sampler.hpp)
and, for the macOS x86-64 JIT, a FEXCore code map the embedding writes
(DARWIN_UML_X86_JIT_CODE_MAP). Neither names a file: the host sees code only
as pages of bytes. Each page is known by a content digest (two CRC-32 of its
4 KiB, as zlib computes them; code_page_digest.hpp), and this tool finds the
same digest among the executable pages of the ELF and PE files under the
trees given with --root. A sampled block then belongs to the file, section
and symbol that page and offset lie in; where a file has no symbol the table
says so.

ELF files are placed by their program headers and section headers, symbols
come from .symtab and .dynsym. PE files are placed by their section table
(each executable section as the loader lays it out in memory) and, for
symbols, by the export table: an export is the nearest one at or before the
address, so it is an approximation. Nothing is fetched: no debug-info download
and no symbol server.

A page whose digest no file of the trees has is anonymous (a JIT's output, a
page of a loader's relocated copy, or a file outside the trees). It is
reported with the size and protection of the run of pages around it that the
host sees; the host sees runs of pages, not the guest kernel's mappings, so a
run may span several, and a capped one is a lower bound.

usage: symbolize_x86_guest_samples.py [PROFILE] [--root LABEL=DIR ...]
       [--code-map FILE_OR_DIR] [--top N] [--symbols N] [--json]
Labels name where a tree lives: system (the system image), seed, data (the
data disk) or any word.
"""

from __future__ import annotations
# Standalone runners must not leave source-adjacent bytecode caches.
__import__("sys").dont_write_bytecode = True

import argparse
import bisect
import collections
import dataclasses
import hashlib
import json
import mmap
import os
import pathlib
import struct
import sys
import zlib

PAGE = 4096
IMAGE_SCN_MEM_EXECUTE = 0x20000000
IMAGE_SCN_CNT_CODE = 0x00000020
PF_X = 1
PT_LOAD = 1
SHT_SYMTAB = 2
SHT_DYNSYM = 11
SHF_ALLOC = 2
SHF_EXECINSTR = 4
ELF_MACHINES = {3: "i386", 62: "x86-64"}
PE_MACHINES = {0x14C: "i386", 0x8664: "x86-64"}
CODE_MAP_EXTERNAL = (0xFFFF_FFFF_FFFF_FFFF, 0xFFFF_FFFF)
CODE_MAP_EXECUTABLE = {(0xFFFF_FFFF_FFFF_FFFF, 0xFFFF_FFEE),
                       (0xFFFF_FFFF_FFFF_FFFF, 0xFFFF_FFEF)}


def page_digest(page: bytes) -> int:
    """The 64-bit content identity of one 4 KiB page: two CRC-32, the second
    started from 0x9e3779b9, as code_page_digest.hpp computes it."""
    digest = (zlib.crc32(page, 0x9E3779B9) << 32) | zlib.crc32(page, 0)
    return digest or 1


class FormatError(ValueError):
    pass


# ---- ELF -------------------------------------------------------------------

@dataclasses.dataclass(frozen=True)
class Section:
    name: str
    flags: int
    address: int
    offset: int
    size: int


@dataclasses.dataclass(frozen=True)
class Segment:
    offset: int
    file_size: int
    address: int
    flags: int


class ElfFile:
    """The parts of an x86 ELF file the profile needs, read from `data`."""

    def __init__(self, data) -> None:
        self.data = data
        if len(data) < 52 or data[:4] != b"\x7fELF" or data[5] != 1:
            raise FormatError("not a little-endian ELF file")
        self.wide = data[4] == 2
        if data[4] not in (1, 2):
            raise FormatError("unknown ELF class")
        machine = struct.unpack_from("<H", data, 18)[0]
        if machine not in ELF_MACHINES:
            raise FormatError("not an x86 ELF file")
        self.machine = ELF_MACHINES[machine]
        if self.wide:
            (phoff, shoff) = struct.unpack_from("<QQ", data, 32)
            (phentsize, phnum, shentsize, shnum, shstrndx) = \
                struct.unpack_from("<HHHHH", data, 54)
        else:
            (phoff, shoff) = struct.unpack_from("<II", data, 28)
            (phentsize, phnum, shentsize, shnum, shstrndx) = \
                struct.unpack_from("<HHHHH", data, 42)
        self.segments = self._segments(phoff, phentsize, phnum)
        self.sections = self._sections(shoff, shentsize, shnum, shstrndx)
        self._symbols: list[tuple[int, int, str]] | None = None
        self._starts: list[int] = []

    def _segments(self, phoff: int, size: int, count: int) -> list[Segment]:
        segments = []
        for index in range(count):
            at = phoff + index * size
            if at + size > len(self.data):
                break
            if self.wide:
                kind, flags, offset, address, _, file_size = \
                    struct.unpack_from("<IIQQQQ", self.data, at)
            else:
                kind, offset, address, _, file_size, _, flags = \
                    struct.unpack_from("<IIIIIII", self.data, at)
            if kind == PT_LOAD:
                segments.append(Segment(offset, file_size, address, flags))
        return segments

    def _sections(self, shoff: int, size: int, count: int,
                  names_index: int) -> list[Section]:
        raw = []
        for index in range(count):
            at = shoff + index * size
            if shoff == 0 or at + size > len(self.data):
                break
            if self.wide:
                fields = struct.unpack_from("<IIQQQQIIQQ", self.data, at)
            else:
                fields = struct.unpack_from("<IIIIIIIIII", self.data, at)
            raw.append(fields)
        self._raw_sections = raw
        names = b""
        if 0 < names_index < len(raw):
            offset, length = raw[names_index][4], raw[names_index][5]
            names = bytes(self.data[offset:offset + length])
        sections = []
        for fields in raw:
            start = fields[0]
            end = names.find(b"\0", start) if names else -1
            name = names[start:end].decode("latin-1") if end >= 0 else ""
            sections.append(Section(name, fields[2], fields[3], fields[4],
                                    fields[5]))
        return sections

    def executable_pages(self) -> list[int]:
        """Indexes of the file's pages that an executable segment maps."""
        pages: set[int] = set()
        for segment in self.segments:
            if segment.flags & PF_X and segment.file_size:
                first = segment.offset // PAGE
                last = (segment.offset + segment.file_size - 1) // PAGE
                pages.update(range(first, last + 1))
        return sorted(pages)

    def page(self, index: int) -> bytes:
        """The page as a mapping of the file holds it: zeros past the end."""
        chunk = bytes(self.data[index * PAGE:(index + 1) * PAGE])
        return chunk + bytes(PAGE - len(chunk))

    def address_of(self, offset: int) -> int | None:
        for segment in self.segments:
            if segment.offset <= offset < segment.offset + segment.file_size:
                return segment.address + offset - segment.offset
        return None

    def section_at(self, address: int) -> str:
        for section in self.sections:
            if section.flags & SHF_ALLOC and \
                    section.address <= address < section.address + section.size:
                return section.name
        return "?"

    def symbol_at(self, address: int) -> tuple[str, int] | None:
        if self._symbols is None:
            self._symbols = self._load_symbols()
            self._starts = [value for value, _, _ in self._symbols]
        at = bisect.bisect_right(self._starts, address) - 1
        # The nearest symbol at or before the address that contains it; a
        # few earlier ones are tried for a short symbol inside a long one.
        for back in range(8):
            if at - back < 0:
                break
            value, size, name = self._symbols[at - back]
            if value <= address < value + max(size, 1):
                return name, address - value
        return None

    def _load_symbols(self) -> list[tuple[int, int, str]]:
        found: dict[tuple[int, str], int] = {}
        for position, fields in enumerate(self._raw_sections):
            kind, link = fields[1], fields[6]
            if kind not in (SHT_SYMTAB, SHT_DYNSYM) or link >= len(self.sections):
                continue
            table = self.sections[position]
            names_section = self.sections[link]
            names = bytes(self.data[names_section.offset:
                                    names_section.offset + names_section.size])
            entry = 24 if self.wide else 16
            body = bytes(self.data[table.offset:table.offset + table.size])
            for at in range(0, len(body) - entry + 1, entry):
                if self.wide:
                    name, info, _, index, value, size = \
                        struct.unpack_from("<IBBHQQ", body, at)
                else:
                    name, value, size, info, _, index = \
                        struct.unpack_from("<IIIBBH", body, at)
                symbol_type = info & 15
                if index == 0 or index >= 0xFF00 or not value:
                    continue
                if symbol_type not in (0, 2, 10) or (symbol_type == 0 and not size):
                    continue
                end = names.find(b"\0", name)
                text = names[name:end].decode("latin-1") if end >= 0 else ""
                if not text or text.startswith("$"):
                    continue
                found[(value, text)] = size
        return sorted((value, size, name) for (value, name), size in found.items())


# ---- PE --------------------------------------------------------------------

@dataclasses.dataclass(frozen=True)
class PeSection:
    name: str
    virtual_size: int
    rva: int
    raw_size: int
    raw_offset: int
    flags: int

    @property
    def executable(self) -> bool:
        return bool(self.flags & (IMAGE_SCN_MEM_EXECUTE | IMAGE_SCN_CNT_CODE))

    @property
    def loaded_size(self) -> int:
        """The bytes of the section the loader copies, as it lays them out."""
        return min(self.raw_size, self.virtual_size or self.raw_size)


class PeFile:
    """The parts of an x86 PE image the profile needs. The loaded image is
    modelled as the section table says: each section at its RVA, zeros past
    its data, no relocation applied."""

    def __init__(self, data) -> None:
        self.data = data
        if len(data) < 0x40 or data[:2] != b"MZ":
            raise FormatError("not a PE file")
        (lfanew,) = struct.unpack_from("<I", data, 0x3C)
        if lfanew + 24 > len(data) or data[lfanew:lfanew + 4] != b"PE\0\0":
            raise FormatError("not a PE file")
        machine, count, _, _, _, optional_size, _ = \
            struct.unpack_from("<HHIIIHH", data, lfanew + 4)
        if machine not in PE_MACHINES:
            raise FormatError("not an x86 PE file")
        self.machine = PE_MACHINES[machine]
        optional = lfanew + 24
        (magic,) = struct.unpack_from("<H", data, optional)
        directory = optional + (112 if magic == 0x20B else 96)
        self.export_rva = self.export_size = 0
        if magic in (0x10B, 0x20B) and optional_size >= directory - optional + 8:
            self.export_rva, self.export_size = struct.unpack_from(
                "<II", data, directory)
        self.sections = []
        table = optional + optional_size
        for index in range(count):
            at = table + index * 40
            if at + 40 > len(data):
                break
            name, vsize, rva, raw_size, raw_offset = struct.unpack_from(
                "<8sIIII", data, at)
            (flags,) = struct.unpack_from("<I", data, at + 36)
            self.sections.append(PeSection(
                name.rstrip(b"\0").decode("latin-1"), vsize, rva, raw_size,
                raw_offset, flags))
        self._exports: list[tuple[int, str]] | None = None
        self._starts: list[int] = []

    def executable_pages(self) -> list[int]:
        """Indexes of the loaded image's pages that an executable section
        has data in."""
        pages: set[int] = set()
        for section in self.sections:
            if section.executable and section.loaded_size:
                pages.update(range(section.rva // PAGE,
                                   (section.rva + section.loaded_size - 1) // PAGE + 1))
        return sorted(pages)

    def page(self, index: int) -> bytes:
        image = bytearray(PAGE)
        base = index * PAGE
        for section in self.sections:
            if not section.executable:
                continue
            low = max(base, section.rva)
            high = min(base + PAGE, section.rva + section.loaded_size)
            if low >= high:
                continue
            start = section.raw_offset + low - section.rva
            chunk = bytes(self.data[start:start + high - low])
            image[low - base:low - base + len(chunk)] = chunk
        return bytes(image)

    def section_at(self, rva: int) -> str:
        for section in self.sections:
            if section.rva <= rva < section.rva + max(section.virtual_size,
                                                      section.raw_size):
                return section.name
        return "?"

    def symbol_at(self, rva: int) -> tuple[str, int] | None:
        if self._exports is None:
            self._exports = self._load_exports()
            self._starts = [value for value, _ in self._exports]
        at = bisect.bisect_right(self._starts, rva) - 1
        if at < 0:
            return None
        value, name = self._exports[at]
        # An export names the code from its entry to the next one's, so a
        # long distance means the code is not an export's.
        if rva - value > 0x10000:
            return None
        return name, rva - value

    def _read_rva(self, rva: int, size: int) -> bytes:
        for section in self.sections:
            if section.rva <= rva < section.rva + section.raw_size:
                start = section.raw_offset + rva - section.rva
                return bytes(self.data[start:start + size])
        return b""

    def _load_exports(self) -> list[tuple[int, str]]:
        if not self.export_rva:
            return []
        header = self._read_rva(self.export_rva, 40)
        if len(header) < 40:
            return []
        (_, _, _, _, _, base, functions, names, address_of_functions,
         address_of_names, address_of_ordinals) = struct.unpack("<IIHHIIIIIII", header)
        table = self._read_rva(address_of_functions, 4 * functions)
        name_table = self._read_rva(address_of_names, 4 * names)
        ordinal_table = self._read_rva(address_of_ordinals, 2 * names)
        if len(table) < 4 * functions or len(name_table) < 4 * names or \
                len(ordinal_table) < 2 * names:
            return []
        named: dict[int, str] = {}
        for index in range(names):
            (name_rva,) = struct.unpack_from("<I", name_table, 4 * index)
            (ordinal,) = struct.unpack_from("<H", ordinal_table, 2 * index)
            raw = self._read_rva(name_rva, 256)
            named[ordinal] = raw.split(b"\0", 1)[0].decode("latin-1")
        found = []
        for index in range(functions):
            (rva,) = struct.unpack_from("<I", table, 4 * index)
            # An RVA inside the export directory forwards to another DLL.
            if not rva or self.export_rva <= rva < self.export_rva + self.export_size:
                continue
            found.append((rva, named.get(index, f"ordinal#{base + index}")))
        return sorted(found)


# ---- the files of the trees ------------------------------------------------

@dataclasses.dataclass
class IndexedFile:
    path: str
    root: str
    kind: str
    size: int
    content_id: str
    image: ElfFile | PeFile
    order: int = 0

    def locate(self, page: int, offset: int) -> tuple[str, str]:
        """The section and symbol (with its offset) at `offset` in the
        indexed page `page`."""
        if isinstance(self.image, ElfFile):
            address = self.image.address_of(page * PAGE + offset)
            if address is None:
                return "?", ""
            section = self.image.section_at(address)
            symbol = self.image.symbol_at(address)
        else:
            address = page * PAGE + offset
            section = self.image.section_at(address)
            symbol = self.image.symbol_at(address)
        return section, f"{symbol[0]}+{symbol[1]:#x}" if symbol else ""


class Index:
    """The executable pages of the ELF and PE files under the roots."""

    def __init__(self) -> None:
        self.files: list[IndexedFile] = []
        self.pages: dict[int, list[tuple[int, int]]] = {}
        self.labels: dict[str, int] = {}
        self.skipped = 0

    def add_root(self, label: str, root: pathlib.Path) -> None:
        self.labels.setdefault(label, len(self.labels))
        for directory, names, files in os.walk(root):
            names.sort()
            for name in sorted(files):
                path = pathlib.Path(directory) / name
                try:
                    if path.is_symlink() or not path.is_file():
                        continue
                    self.add_file(label, path, str(path.relative_to(root)))
                except (OSError, FormatError, struct.error):
                    self.skipped += 1

    def add_file(self, label: str, path: pathlib.Path, shown: str) -> None:
        self.labels.setdefault(label, len(self.labels))
        size = path.stat().st_size
        if size < 64:
            return
        with open(path, "rb") as handle:
            magic = handle.read(4)
            if magic[:4] != b"\x7fELF" and magic[:2] != b"MZ":
                return
            with mmap.mmap(handle.fileno(), 0, access=mmap.ACCESS_READ) as data:
                image: ElfFile | PeFile = ElfFile(data) \
                    if magic[:4] == b"\x7fELF" else PeFile(data)
                digests = [(index, page_digest(image.page(index)))
                           for index in image.executable_pages()]
                # The map closes with this block: symbols are read from the
                # file again, in slices, when a lookup asks.
                image.data = _LazyFile(path)
        if not digests:
            return
        identity = hashlib.sha256(b"".join(
            digest.to_bytes(8, "little") for _, digest in digests) +
            size.to_bytes(8, "little")).hexdigest()[:16]
        position = len(self.files)
        self.files.append(IndexedFile(
            shown, label, "ELF" if isinstance(image, ElfFile) else "PE", size,
            identity, image, self.labels[label]))
        for index, digest in digests:
            self.pages.setdefault(digest, []).append((position, index))

    def find(self, digest: int) -> list[tuple[IndexedFile, int]]:
        return [(self.files[position], page)
                for position, page in self.pages.get(digest, [])]


class _LazyFile:
    """The bytes of a large file, read in slices when a lookup asks."""

    def __init__(self, path: pathlib.Path) -> None:
        self.path = path
        self.size = path.stat().st_size

    def __len__(self) -> int:
        return self.size

    def __getitem__(self, key):
        with open(self.path, "rb") as handle:
            if isinstance(key, slice):
                start, stop, _ = key.indices(self.size)
                handle.seek(start)
                return handle.read(max(stop - start, 0))
            handle.seek(key)
            return handle.read(1)[0]


# ---- the profile -----------------------------------------------------------

@dataclasses.dataclass
class Block:
    count: int
    generation: int
    begin: int
    end: int
    mode: str
    thread: int
    digest: int


@dataclasses.dataclass
class PageInfo:
    digest: int
    protection: str
    immutable: bool
    run_begin: int
    run_end: int
    capped: bool


@dataclasses.dataclass
class Profile:
    header: dict[str, int]
    blocks: list[Block]
    pages: dict[tuple[int, int], PageInfo]
    code: dict[int, list[tuple[int, int]]]
    host: list[tuple[int, str]]
    gadget: list[tuple[int, str]]


def read_profile(path: pathlib.Path) -> Profile:
    header: dict[str, int] = {}
    blocks: list[Block] = []
    pages: dict[tuple[int, int], PageInfo] = {}
    code: dict[int, list[tuple[int, int]]] = {}
    host: list[tuple[int, str]] = []
    gadget: list[tuple[int, str]] = []
    for line in path.read_text(errors="replace").splitlines():
        if line.startswith("# x86 guest code samples"):
            for field in line.split("\t")[1:]:
                key, _, value = field.rpartition(" ")
                if value.isdigit():
                    header[key] = int(value)
            continue
        if not line or line.startswith("#"):
            continue
        fields = line.split("\t")
        kind = fields[0]
        try:
            if kind == "block":
                blocks.append(Block(int(fields[1]), int(fields[2]),
                                    int(fields[3], 0), int(fields[4], 0),
                                    fields[5], int(fields[6], 0),
                                    int(fields[7], 0)))
            elif kind == "page":
                pages[(int(fields[1]), int(fields[2], 0))] = PageInfo(
                    int(fields[3], 0), fields[4], fields[5] == "1",
                    int(fields[6], 0), int(fields[7], 0), fields[8] == "1")
            elif kind == "code":
                ranges = []
                for item in fields[2].split(","):
                    low, _, high = item.partition("-")
                    ranges.append((int(low, 16), int(high, 16)))
                code[int(fields[1], 0)] = ranges
            elif kind == "host":
                host.append((int(fields[1]), fields[2]))
            elif kind == "gadget":
                gadget.append((int(fields[1]), fields[2]))
        except (IndexError, ValueError) as error:
            raise FormatError(f"{path}: cannot read {line!r}: {error}") from None
    return Profile(header, blocks, pages, code, host, gadget)


def read_code_map(path: pathlib.Path) -> dict[int, set[int]]:
    """The entry blocks of FEXCore code maps: for each file id, which block
    offsets were compiled. `path` is one file or a directory of them. The
    embedding writes the page digest as the id and the offset within the
    page."""
    files = sorted(path.iterdir()) if path.is_dir() else [path]
    entries: dict[int, set[int]] = collections.defaultdict(set)
    for file in files:
        data = file.read_bytes()
        at = 0
        while at + 12 <= len(data):
            file_id, offset = struct.unpack_from("<QI", data, at)
            marker = (file_id, offset)
            if marker == CODE_MAP_EXTERNAL:
                # The library's id and its path, padded to four bytes.
                end = data.find(b"\0", at + 20)
                if end < 0:
                    break
                at += (end + 1 - at + 3) & ~3
            elif marker in CODE_MAP_EXECUTABLE:
                at += 20
            else:
                entries[file_id].add(offset)
                at += 12
    return dict(entries)


# ---- attribution -----------------------------------------------------------

@dataclasses.dataclass
class Row:
    kind: str
    where: str
    path: str
    content_id: str = ""
    samples: int = 0
    executed_bytes: int = 0
    jit_entries: int = 0
    aliases: int = 0
    sections: collections.Counter = dataclasses.field(
        default_factory=collections.Counter)
    symbols: collections.Counter = dataclasses.field(
        default_factory=collections.Counter)


@dataclasses.dataclass
class Report:
    rows: list[Row]
    total_samples: int
    guest_samples: int
    host_samples: int
    unattributed_samples: int
    unmatched_executed_bytes: int
    unmatched_jit_entries: int
    top_host: list[tuple[int, str]]


def describe_size(size: int) -> str:
    for unit, scale in (("GiB", 1 << 30), ("MiB", 1 << 20), ("KiB", 1 << 10)):
        if size >= scale:
            return f"{size / scale:.1f} {unit}"
    return f"{size} B"


def attribute(profile: Profile, index: Index,
              code_map: dict[int, set[int]] | None = None) -> Report:
    by_file: dict[int, Row] = {}
    anonymous: dict[tuple[int, int, int, str], Row] = {}
    unresolved = Row("unresolved", "-", "[page not described]")
    guest = 0
    unattributed = 0

    def file_row(found: list[tuple[IndexedFile, int]]) -> tuple[Row, IndexedFile, int]:
        # Identical files under several names: the first root given, then
        # the path.
        chosen = min(found, key=lambda item: (item[0].order, item[0].path, item[1]))
        file, page = chosen
        row = by_file.setdefault(id(file), Row(
            file.kind, file.root, file.path, file.content_id,
            aliases=len({id(item[0]) for item in found}) - 1))
        return row, file, page

    for block in profile.blocks:
        guest += block.count
        found = index.find(block.digest) if block.digest else []
        if found:
            row, file, page = file_row(found)
            section, symbol = file.locate(page, block.begin % PAGE)
            row.samples += block.count
            row.sections[section] += block.count
            row.symbols[symbol or f"{section} (no symbol)"] += block.count
            continue
        info = profile.pages.get((block.generation, block.begin - block.begin % PAGE))
        if info is None:
            unresolved.samples += block.count
            unattributed += block.count
            continue
        key = (block.generation, info.run_begin, info.run_end, info.protection)
        label = (f"[anonymous {info.protection} {info.run_begin:#x}-{info.run_end:#x}, "
                 f"{'at least ' if info.capped else ''}"
                 f"{describe_size(info.run_end - info.run_begin)}]")
        row = anonymous.setdefault(key, Row("anon", "-", label))
        row.samples += block.count
        unattributed += block.count

    unmatched_bytes = 0
    for digest, ranges in profile.code.items():
        found = index.find(digest)
        size = sum(high - low for low, high in ranges)
        if found:
            row, _, _ = file_row(found)
            row.executed_bytes += size
        else:
            unmatched_bytes += size

    unmatched_entries = 0
    for digest, offsets in (code_map or {}).items():
        found = index.find(digest)
        if found:
            row, _, _ = file_row(found)
            row.jit_entries += len(offsets)
        else:
            unmatched_entries += len(offsets)

    rows = list(by_file.values()) + list(anonymous.values())
    if unresolved.samples:
        rows.append(unresolved)
    rows.sort(key=lambda row: (-row.samples, -row.executed_bytes,
                               -row.jit_entries, row.path))
    host_samples = profile.header.get("host", 0)
    return Report(rows, guest + host_samples, guest, host_samples, unattributed,
                  unmatched_bytes, unmatched_entries,
                  sorted(profile.host, reverse=True)[:10])


def render(report: Report, top: int, symbols: int) -> str:
    lines = []
    total = max(report.guest_samples, 1)
    lines.append(f"guest samples {report.guest_samples}, host samples "
                 f"{report.host_samples} ({100.0 * report.host_samples / max(report.total_samples, 1):.1f}% "
                 f"of all), not in a file {report.unattributed_samples} "
                 f"({100.0 * report.unattributed_samples / total:.1f}% of guest)")
    lines.append(f"{'rank':>4} {'share':>6} {'samples':>8} {'kind':<6} "
                 f"{'where':<8} {'code bytes':>10} {'jit entries':>11} "
                 f"{'content id':<16}  path")
    for rank, row in enumerate(report.rows[:top], 1):
        lines.append(f"{rank:>4} {100.0 * row.samples / total:>5.1f}% "
                     f"{row.samples:>8} {row.kind:<6} {row.where:<8} "
                     f"{row.executed_bytes if row.kind in ('ELF', 'PE') else '-':>10} "
                     f"{row.jit_entries if row.kind in ('ELF', 'PE') else '-':>11} "
                     f"{row.content_id or '-':<16}  {row.path}"
                     f"{f' (+{row.aliases} identical)' if row.aliases else ''}")
        for name, count in row.symbols.most_common(symbols):
            lines.append(f"{'':>20}{count:>8}  {name}")
    if len(report.rows) > top:
        rest = sum(row.samples for row in report.rows[top:])
        lines.append(f"      {len(report.rows) - top} more rows, {rest} samples")
    lines.append(f"executed code in pages no file of the trees has: "
                 f"{report.unmatched_executed_bytes} bytes; JIT entry blocks "
                 f"likewise: {report.unmatched_jit_entries}")
    return "\n".join(lines)


def as_json(report: Report) -> dict:
    return {
        "guest_samples": report.guest_samples,
        "host_samples": report.host_samples,
        "unattributed_samples": report.unattributed_samples,
        "unmatched_executed_bytes": report.unmatched_executed_bytes,
        "unmatched_jit_entries": report.unmatched_jit_entries,
        "rows": [{
            "kind": row.kind, "where": row.where, "path": row.path,
            "content_id": row.content_id, "samples": row.samples,
            "executed_bytes": row.executed_bytes,
            "jit_entries": row.jit_entries, "identical_files": row.aliases,
            "sections": dict(row.sections.most_common()),
            "symbols": dict(row.symbols.most_common(20)),
        } for row in report.rows],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("profile", type=pathlib.Path, nargs="?",
                        help="the gadget engine's sample file; a JIT run "
                        "has only its code map")
    parser.add_argument("--root", action="append", default=[],
                        metavar="LABEL=DIR",
                        help="a tree of files, labelled with where it lives")
    parser.add_argument("--code-map", type=pathlib.Path,
                        help="a FEXCore code map the JIT wrote, or a directory of them")
    parser.add_argument("--top", type=int, default=30)
    parser.add_argument("--symbols", type=int, default=0,
                        help="the symbols to list under each file")
    parser.add_argument("--json", action="store_true")
    arguments = parser.parse_args(argv)
    if arguments.profile is None and arguments.code_map is None:
        parser.error("name a profile, a code map or both")
    index = Index()
    for item in arguments.root:
        label, separator, directory = item.partition("=")
        if not separator or not label or not directory:
            parser.error(f"--root wants LABEL=DIR, not {item!r}")
        if not pathlib.Path(directory).is_dir():
            parser.error(f"{directory} is not a directory")
        index.add_root(label, pathlib.Path(directory))
    try:
        profile = (read_profile(arguments.profile) if arguments.profile
                   else Profile({}, [], {}, {}, [], []))
        code_map = read_code_map(arguments.code_map) if arguments.code_map else None
    except (OSError, FormatError) as error:
        print(f"{error}", file=sys.stderr)
        return 1
    report = attribute(profile, index, code_map)
    if arguments.json:
        json.dump(as_json(report), sys.stdout, indent=2)
        print()
    else:
        print(render(report, arguments.top, arguments.symbols))
    return 0


if __name__ == "__main__":
    sys.exit(main())
