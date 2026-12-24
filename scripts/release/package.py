"""Checks of a finished package that need no installed app.

    package.py mac ARCHIVE VERSION ARCH    the .app.tar.gz, as SoluxHub reads it
    package.py linux APPIMAGE ARCH         runtime, architecture, no update information
    package.py windows INSTALLER           it asks for no administrator rights

ARCH is ``aarch64`` or ``x86_64``.
"""

from __future__ import annotations

import plistlib
import posixpath
import struct
import sys
import tarfile
from pathlib import Path, PurePosixPath

from files import APP_ID, APP_NAME

APP = f"{APP_NAME}.app"
MAX_ENTRIES = 100_000
MAX_UNPACKED = 2_000 * 1000 * 1000
MAX_RATIO = 10
MAX_MINIMUM_MACOS = (14, 4)

MACH_O_64 = 0xFEEDFACF
UNIVERSAL = {0xCAFEBABE, 0xCAFEBABF}
CPU = {"aarch64": 0x0100000C, "x86_64": 0x01000007}
ELF_MACHINE = {"aarch64": 183, "x86_64": 62}
PT_INTERP = 3


def _mach_o_problem(name: str, head: bytes, arch: str) -> str | None:
    """Why a program is not for exactly ``arch``, or None. Other files pass."""
    if len(head) < 8:
        return None
    if struct.unpack(">I", head[:4])[0] in UNIVERSAL:
        return f"{name} is a universal binary"
    magic, cpu = struct.unpack("<II", head[:8])
    if magic == MACH_O_64 and cpu != CPU[arch]:
        return f"{name} is not built for {arch}"
    return None


def mac(archive: Path, version: str, arch: str) -> list[str]:
    found: list[str] = []
    seen: set[str] = set()
    unpacked = programs = 0
    info = None
    with tarfile.open(archive, "r:gz") as tar:
        members = tar.getmembers()
        for member in members:
            name = member.name.rstrip("/")
            path = PurePosixPath(name)
            if path.is_absolute() or ".." in path.parts or path.parts[0] != APP:
                found.append(f"{name} is outside {APP}")
            if path.name.startswith("._"):
                found.append(f"{name} is a hidden macOS file")
            if name.casefold() in seen:
                found.append(f"{name} differs from another name only in its case")
            seen.add(name.casefold())
            if member.issym():
                target = posixpath.normpath(
                    posixpath.join(path.parent, member.linkname)
                )
                if member.linkname.startswith("/") or target.split("/")[0] != APP:
                    found.append(f"the link {name} leaves the app")
            elif member.isreg():
                unpacked += member.size
                content = tar.extractfile(member)
                head = content.read(8)
                problem = _mach_o_problem(name, head, arch)
                if problem:
                    found.append(problem)
                programs += head[:4] == struct.pack("<I", MACH_O_64)
                if name == f"{APP}/Contents/Info.plist":
                    info = plistlib.loads(head + content.read())
            elif not member.isdir():
                found.append(f"{name} is neither a folder, a file nor a link")
    if len(members) > MAX_ENTRIES:
        found.append(f"{len(members)} entries, more than {MAX_ENTRIES}")
    if unpacked > MAX_UNPACKED or unpacked > MAX_RATIO * archive.stat().st_size:
        found.append(f"unpacks to {unpacked} bytes, too much for its size")
    if not programs:
        found.append("contains no program")
    if info is None:
        return [*found, f"{APP}/Contents/Info.plist is missing"]
    if info.get("CFBundleIdentifier") != APP_ID:
        found.append(f"the bundle ID is {info.get('CFBundleIdentifier')}, not {APP_ID}")
    if info.get("CFBundleShortVersionString") != version:
        found.append(
            f"the version is {info.get('CFBundleShortVersionString')}, not {version}"
        )
    minimum = str(info.get("LSMinimumSystemVersion", ""))
    numbers = tuple(int(part) for part in minimum.split(".") if part.isdigit())
    if not numbers or numbers > MAX_MINIMUM_MACOS:
        found.append(
            f"LSMinimumSystemVersion is {minimum or 'missing'}, not 14.4 or lower"
        )
    return found


def linux(appimage: Path, arch: str) -> list[str]:
    data = appimage.read_bytes()
    if data[:4] != b"\x7fELF" or data[4:6] != b"\x02\x01":
        return ["is not a 64-bit Linux program"]
    found = []
    if data[8:11] != b"AI\x02":
        found.append("is not a type 2 AppImage")
    if struct.unpack_from("<H", data, 18)[0] != ELF_MACHINE[arch]:
        found.append(f"is not built for {arch}")
    program_table, section_table = struct.unpack_from("<QQ", data, 32)
    entry, entries, section, sections, strings = struct.unpack_from("<5H", data, 54)
    kinds = [
        struct.unpack_from("<I", data, program_table + number * entry)[0]
        for number in range(entries)
    ]
    # The static runtime mounts the file itself. One with an interpreter needs libfuse2.
    if PT_INTERP in kinds:
        found.append("has the old runtime, which needs libfuse2")

    def header(number: int) -> tuple[int, ...]:
        return struct.unpack_from("<IIQQQQ", data, section_table + number * section)

    names = data[header(strings)[4] :]
    for number in range(sections):
        name, _, _, _, offset, size = header(number)
        if names[name : names.index(b"\0", name)] == b".upd_info":
            if data[offset : offset + size].strip(b"\0"):
                found.append("contains update information")
    return found


def windows(installer: Path) -> list[str]:
    data = installer.read_bytes()
    if data[:2] != b"MZ":
        return ["is not a Windows program"]
    # RequestExecutionLevel user in NSIS writes this into the manifest.
    if b'level="asInvoker"' not in data:
        return ["asks for administrator rights"]
    return []


def main(argv: list[str]) -> int:
    match argv:
        case ["mac", file, version, ("aarch64" | "x86_64") as arch]:
            found = mac(Path(file), version, arch)
        case ["linux", file, ("aarch64" | "x86_64") as arch]:
            found = linux(Path(file), arch)
        case ["windows", file]:
            found = windows(Path(file))
        case _:
            print(__doc__, file=sys.stderr)
            return 2
    for problem in found:
        print(f"::error::{Path(file).name}: {problem}")
    if not found:
        print(f"{Path(file).name}: OK")
    return 1 if found else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
