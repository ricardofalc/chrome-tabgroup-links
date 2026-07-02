#!/usr/bin/env python3
"""Extract links from a Chrome tab group by reading local session files.

This parses Chromium/Chrome SNSS session command files directly. It does not
talk to Chrome and does not require an extension, but it depends on Chrome's
current on-disk session format.
"""

from __future__ import annotations

import argparse
import json
import shutil
import struct
import sys
import tempfile
from pathlib import Path


COMMAND_SET_TAB_INDEX_IN_WINDOW = 2
COMMAND_UPDATE_TAB_NAVIGATION = 6
COMMAND_SET_SELECTED_NAVIGATION_INDEX = 7
COMMAND_TAB_CLOSED = 16
COMMAND_SET_TAB_GROUP = 25
COMMAND_SET_TAB_GROUP_METADATA = 27


class PickleReader:
    """Minimal reader for the base::Pickle fields used in Chrome sessions."""

    def __init__(self, data: bytes) -> None:
        self.data = data
        self.offset = 4  # First uint32 is the Pickle payload size.

    def _align(self) -> None:
        self.offset = (self.offset + 3) & ~3

    def read_int(self) -> int:
        value = struct.unpack_from("<i", self.data, self.offset)[0]
        self.offset += 4
        return value

    def read_uint32(self) -> int:
        value = struct.unpack_from("<I", self.data, self.offset)[0]
        self.offset += 4
        return value

    def read_uint64(self) -> int:
        value = struct.unpack_from("<Q", self.data, self.offset)[0]
        self.offset += 8
        return value

    def read_bool(self) -> bool:
        return self.read_int() != 0

    def read_string(self) -> str:
        length = self.read_int()
        if length < 0 or self.offset + length > len(self.data):
            raise ValueError(f"invalid string length {length}")
        value = self.data[self.offset : self.offset + length].decode(
            "utf-8", "replace"
        )
        self.offset += length
        self._align()
        return value

    def read_string16(self) -> str:
        length = self.read_int()
        byte_length = length * 2
        if length < 0 or self.offset + byte_length > len(self.data):
            raise ValueError(f"invalid string16 length {length}")
        value = self.data[self.offset : self.offset + byte_length].decode(
            "utf-16le", "replace"
        )
        self.offset += byte_length
        self._align()
        return value


def iter_session_commands(path: Path):
    data = path.read_bytes()
    if data[:4] != b"SNSS":
        raise ValueError(f"{path} is not an SNSS session file")

    offset = 8
    while offset + 2 <= len(data):
        size = struct.unpack_from("<H", data, offset)[0]
        if size == 0 or offset + 2 + size > len(data):
            break

        command_id = data[offset + 2]
        payload = data[offset + 3 : offset + 2 + size]
        yield command_id, payload
        offset += 2 + size


def default_sessions_dirs() -> list[Path]:
    home = Path.home()
    return [
        home / ".var/app/com.google.Chrome/config/google-chrome/Default/Sessions",
        home / ".config/google-chrome/Default/Sessions",
        home / ".config/chromium/Default/Sessions",
        home / ".config/google-chrome/Profile 1/Sessions",
        home / ".config/chromium/Profile 1/Sessions",
    ]


def resolve_sessions_dir(value: str | None) -> Path:
    if value:
        path = Path(value).expanduser()
        if path.name == "Sessions":
            return path
        if (path / "Sessions").is_dir():
            return path / "Sessions"
        return path

    for path in default_sessions_dirs():
        if path.is_dir():
            return path

    candidates = "\n".join(f"  - {path}" for path in default_sessions_dirs())
    raise SystemExit(f"No Chrome Sessions directory found. Checked:\n{candidates}")


def snapshot_session_files(sessions_dir: Path) -> list[Path]:
    session_files = sorted(sessions_dir.glob("Session_*"), key=lambda p: p.stat().st_mtime)
    if not session_files:
        raise SystemExit(f"No Session_* files found in {sessions_dir}")

    snapshot_dir = Path(tempfile.mkdtemp(prefix="chrome-session-snapshot-"))
    copied: list[Path] = []
    for source in session_files:
        target = snapshot_dir / source.name
        shutil.copy2(source, target)
        copied.append(target)
    return copied


def parse_group_metadata(payload: bytes):
    reader = PickleReader(payload)
    high = reader.read_uint64()
    low = reader.read_uint64()
    title = reader.read_string16()
    color = reader.read_uint32()
    collapsed = reader.read_bool()
    has_guid = reader.read_bool()
    guid = reader.read_string() if has_guid else None
    return (high, low), {
        "title": title,
        "color": color,
        "collapsed": collapsed,
        "guid": guid,
    }


def parse_tab_group(payload: bytes):
    # C++ payload is a struct with padding on 64-bit builds:
    # int32 tab_id; padding; uint64 token_high; uint64 token_low; bool has_group.
    if len(payload) < 25:
        raise ValueError("tab group payload too short")
    tab_id = struct.unpack_from("<i", payload, 0)[0]
    high = struct.unpack_from("<Q", payload, 8)[0]
    low = struct.unpack_from("<Q", payload, 16)[0]
    has_group = payload[24] != 0
    return tab_id, ((high, low) if has_group else None)


def parse_tab_index(payload: bytes):
    if len(payload) < 8:
        raise ValueError("tab index payload too short")
    tab_id, index = struct.unpack_from("<ii", payload, 0)
    return tab_id, index


def parse_selected_navigation_index(payload: bytes):
    if len(payload) < 8:
        raise ValueError("selected navigation payload too short")
    tab_id, index = struct.unpack_from("<ii", payload, 0)
    return tab_id, index


def parse_tab_closed(payload: bytes):
    if len(payload) < 4:
        raise ValueError("tab closed payload too short")
    return struct.unpack_from("<i", payload, 0)[0]


def parse_navigation(payload: bytes):
    reader = PickleReader(payload)
    tab_id = reader.read_int()
    nav_index = reader.read_int()
    url = reader.read_string()
    title = reader.read_string16()
    reader.read_string()  # encoded page state
    transition = reader.read_int()
    return tab_id, nav_index, {"url": url, "title": title, "transition": transition}


def parse_session_file(path: Path):
    groups: dict[tuple[int, int], dict] = {}
    tab_groups: dict[int, tuple[int, int]] = {}
    tab_indices: dict[int, int] = {}
    selected_navs: dict[int, int] = {}
    navs: dict[int, dict[int, dict]] = {}

    for command_id, payload in iter_session_commands(path):
        try:
            if command_id == COMMAND_SET_TAB_GROUP_METADATA:
                token, metadata = parse_group_metadata(payload)
                groups[token] = metadata
            elif command_id == COMMAND_SET_TAB_GROUP:
                tab_id, token = parse_tab_group(payload)
                if token:
                    tab_groups[tab_id] = token
                else:
                    tab_groups.pop(tab_id, None)
            elif command_id == COMMAND_SET_TAB_INDEX_IN_WINDOW:
                tab_id, index = parse_tab_index(payload)
                tab_indices[tab_id] = index
            elif command_id == COMMAND_SET_SELECTED_NAVIGATION_INDEX:
                tab_id, index = parse_selected_navigation_index(payload)
                selected_navs[tab_id] = index
            elif command_id == COMMAND_UPDATE_TAB_NAVIGATION:
                tab_id, nav_index, nav = parse_navigation(payload)
                navs.setdefault(tab_id, {})[nav_index] = nav
            elif command_id == COMMAND_TAB_CLOSED:
                tab_id = parse_tab_closed(payload)
                tab_groups.pop(tab_id, None)
                tab_indices.pop(tab_id, None)
                selected_navs.pop(tab_id, None)
                navs.pop(tab_id, None)
        except (ValueError, struct.error):
            continue

    return {
        "groups": groups,
        "tab_groups": tab_groups,
        "tab_indices": tab_indices,
        "selected_navs": selected_navs,
        "navs": navs,
    }


def find_group_links(session_files: list[Path], group_name: str):
    # Prefer newest snapshots, because Chrome keeps previous session files too.
    for path in sorted(session_files, key=lambda p: p.stat().st_mtime, reverse=True):
        parsed = parse_session_file(path)
        target_tokens = {
            token
            for token, metadata in parsed["groups"].items()
            if metadata["title"].casefold() == group_name.casefold()
        }
        if not target_tokens:
            continue

        rows = []
        for tab_id, token in parsed["tab_groups"].items():
            if token not in target_tokens:
                continue

            tab_navs = parsed["navs"].get(tab_id, {})
            selected_index = parsed["selected_navs"].get(tab_id)
            if selected_index in tab_navs:
                nav = tab_navs[selected_index]
            elif tab_navs:
                nav = tab_navs[max(tab_navs)]
            else:
                nav = {"url": "", "title": ""}

            rows.append(
                {
                    "tab_id": tab_id,
                    "tab_index": parsed["tab_indices"].get(tab_id, 10**9),
                    "url": nav["url"],
                    "title": nav["title"],
                }
            )

        rows.sort(key=lambda item: (item["tab_index"], item["tab_id"]))
        return path, rows, [parsed["groups"][token] for token in target_tokens]

    return None, [], []


def print_rows(rows: list[dict], output_format: str, unique: bool) -> None:
    if unique:
        seen = set()
        rows = [
            row
            for row in rows
            if row["url"] and not (row["url"] in seen or seen.add(row["url"]))
        ]

    if output_format == "json":
        print(json.dumps(rows, indent=2, ensure_ascii=False))
    elif output_format == "markdown":
        for row in rows:
            title = row["title"] or row["url"]
            print(f"- [{title}]({row['url']})")
    elif output_format == "titles":
        for row in rows:
            print(f"{row['title']}\n{row['url']}\n")
    else:
        for row in rows:
            print(row["url"])


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Extract URLs from a Chrome tab group by reading session files."
    )
    parser.add_argument("--group", default="Vacatures", help="Tab group title to extract")
    parser.add_argument(
        "--sessions-dir",
        help="Path to Chrome's Sessions directory, or a profile directory containing it",
    )
    parser.add_argument(
        "--format",
        choices=("urls", "markdown", "titles", "json"),
        default="urls",
        help="Output format",
    )
    parser.add_argument("--unique", action="store_true", help="Remove duplicate URLs")
    args = parser.parse_args()

    sessions_dir = resolve_sessions_dir(args.sessions_dir)
    session_files = snapshot_session_files(sessions_dir)
    source_file, rows, groups = find_group_links(session_files, args.group)

    if not source_file:
        raise SystemExit(f"Tab group not found: {args.group}")

    print_rows(rows, args.format, args.unique)
    print(
        f"\n# Extracted {len(rows)} tabs from group {args.group!r}"
        f" using snapshot {source_file}",
        file=sys.stderr,
    )
    if groups:
        print(f"# Group metadata: {groups[0]}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
