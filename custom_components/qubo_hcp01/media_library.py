"""Private local camera media with bounded storage and five-day retention.

This module has no Home Assistant dependencies. Run its blocking methods in an
executor. One instance owns a root until ``close()``; recordings must finish
writing before ``complete_recording`` is called. The recorder must enforce the
ticket's ``max_bytes`` as well as a duration limit while writing.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
import errno
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import threading
from typing import Any
from uuid import uuid4

RETENTION = timedelta(days=5)
MIN_FREE_BYTES = 256 * 1024 * 1024
MAX_RECORDING_BYTES = 256 * 1024 * 1024
MAX_SNAPSHOT_BYTES = 12 * 1024 * 1024
MAX_MEDIA_ITEMS = 8192
MAX_PENDING_RECORDINGS = 32

_MAX_INDEX_BYTES = 4 * 1024 * 1024
_FORMAT = "qubo_hcp01_media_v1"
_OWNER = ".owner.json"
_INDEX = ".index.json"
_LOCK = ".lock"
_DIRECTORY_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_FILE_FLAGS = os.O_NOFOLLOW | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0)
_HEX = re.compile(r"[0-9a-f]{64}\Z")
_PATH = re.compile(r"([0-9a-f]{64})/(\d{8}T\d{12}Z_[0-9a-f]{32})\.(mp4|jpg)\Z")
_KINDS = frozenset({"manual", "motion", "person"})


class MediaLibraryError(Exception):
    """The private media store cannot safely perform an operation."""


class UnsafeMediaPathError(MediaLibraryError):
    """An expected integration path is a link or has been replaced."""


class MediaStorageFullError(MediaLibraryError):
    """The media limit or minimum free-space reserve would be exceeded."""


@dataclass(frozen=True, slots=True)
class MediaItem:
    relative_path: str
    created_at: datetime
    kind: str
    device_key: str
    size_bytes: int = 0


@dataclass(frozen=True, slots=True)
class RecordingTicket:
    path: Path
    item: MediaItem
    max_bytes: int


@dataclass(frozen=True, slots=True)
class _Record:
    item: MediaItem
    device: int
    inode: int
    max_bytes: int


def _utc(value: datetime | None) -> datetime:
    result = datetime.now(timezone.utc) if value is None else value
    if not isinstance(result, datetime) or result.tzinfo is None or result.utcoffset() is None:
        raise ValueError("An aware creation or retention time is required")
    return result.astimezone(timezone.utc)


def _device_key(device_id: str) -> str:
    if not isinstance(device_id, str) or not device_id or len(device_id) > 1024:
        raise ValueError("A nonempty device identifier of at most 1024 characters is required")
    return hashlib.sha256(device_id.encode("utf-8")).hexdigest()


def _partial_name(item: MediaItem) -> str:
    name = item.relative_path.split("/", 1)[1]
    stem, extension = name.rsplit(".", 1)
    return f"{stem}.partial.{extension}"


def _free_bytes(directory_fd: int) -> int:
    usage = os.fstatvfs(directory_fd)
    return usage.f_bavail * usage.f_frsize


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        written = os.write(fd, view[:1024 * 1024])
        if written <= 0:
            raise OSError("Media write made no progress")
        view = view[written:]


@contextmanager
def _directory(path: Path, *, create: bool = False) -> Iterator[int]:
    """Open every absolute component without traversing directory symlinks."""
    fd = os.open(path.anchor, _DIRECTORY_FLAGS)
    try:
        for component in path.parts[1:]:
            if create:
                with suppress(FileExistsError):
                    os.mkdir(component, 0o700, dir_fd=fd)
            try:
                child = os.open(component, _DIRECTORY_FLAGS, dir_fd=fd)
            except OSError as err:
                if err.errno in (errno.ELOOP, errno.ENOTDIR):
                    raise UnsafeMediaPathError("Media directories must not be symbolic links") from err
                raise
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def _read_json(directory_fd: int, name: str, limit: int) -> Any:
    try:
        fd = os.open(name, os.O_RDONLY | _FILE_FLAGS, dir_fd=directory_fd)
    except OSError as err:
        if err.errno in (errno.ELOOP, errno.ENOTDIR):
            raise UnsafeMediaPathError("Media metadata must not be a symbolic link") from err
        raise
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > limit:
            raise MediaLibraryError("Media metadata is not a bounded private regular file")
        payload = bytearray()
        while len(payload) <= limit:
            block = os.read(fd, min(64 * 1024, limit + 1 - len(payload)))
            if not block:
                break
            payload.extend(block)
        if len(payload) > limit:
            raise MediaLibraryError("Media metadata exceeds the size limit")
        try:
            return json.loads(payload)
        except (UnicodeDecodeError, ValueError, RecursionError) as err:
            raise MediaLibraryError("Media metadata is corrupt; existing files were preserved") from err
    finally:
        os.close(fd)


class LocalMediaLibrary:
    """Register owned media atomically and delete only registered expired files."""

    def __init__(self, root: Path) -> None:
        root = Path(root)
        if ".." in root.parts:
            raise UnsafeMediaPathError("A media root must not contain parent traversal")
        self.root = root.absolute()
        self._mutex = threading.RLock()
        self._lock_fd: int | None = None
        self._root_identity: tuple[int, int] | None = None
        self._library_id = ""
        self._items: dict[str, _Record] = {}
        self._pending: dict[str, _Record] = {}
        self._prepared = False
        self._closed = False

    def prepare(self) -> None:
        """Open a private root, validate its index, and discard owned crash partials.

        A nonempty directory without our ownership marker is never adopted.
        A corrupt manifest fails closed, leaving all media untouched.
        """
        with self._mutex:
            if self._closed:
                raise MediaLibraryError("The media library is closed")
            if self._prepared:
                return
            with _directory(self.root, create=True) as root_fd:
                try:
                    owner = _read_json(root_fd, _OWNER, 1024)
                except FileNotFoundError:
                    with os.scandir(root_fd) as entries:
                        if next(entries, None) is not None:
                            raise MediaLibraryError("Refusing to adopt a nonempty media directory")
                    owner = {"format": _FORMAT, "library_id": uuid4().hex}
                    fd = os.open(_OWNER, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _FILE_FLAGS, 0o600, dir_fd=root_fd)
                    try:
                        os.fchmod(fd, 0o600)
                        _write_all(fd, json.dumps(owner).encode("utf-8"))
                        os.fsync(fd)
                    finally:
                        os.close(fd)
                    os.fsync(root_fd)
                if (
                    not isinstance(owner, dict)
                    or owner.get("format") != _FORMAT
                    or not isinstance(owner.get("library_id"), str)
                    or re.fullmatch(r"[0-9a-f]{32}", owner["library_id"]) is None
                ):
                    raise MediaLibraryError("The media ownership marker is invalid")
                self._library_id = owner["library_id"]
                os.fchmod(root_fd, 0o700)
                try:
                    lock_fd = os.open(_LOCK, os.O_RDWR | os.O_CREAT | _FILE_FLAGS, 0o600, dir_fd=root_fd)
                except OSError as err:
                    if err.errno in (errno.ELOOP, errno.ENOTDIR):
                        raise UnsafeMediaPathError("The media lock must not be a symbolic link") from err
                    raise
                try:
                    info = os.fstat(lock_fd)
                    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                        raise UnsafeMediaPathError("The media lock must be a private regular file")
                    os.fchmod(lock_fd, 0o600)
                    try:
                        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError as err:
                        raise MediaLibraryError("This media directory is already in use") from err
                    self._lock_fd = lock_fd
                    identity = os.fstat(root_fd)
                    self._root_identity = (identity.st_dev, identity.st_ino)
                    try:
                        payload = _read_json(root_fd, _INDEX, _MAX_INDEX_BYTES)
                    except FileNotFoundError:
                        # A missing index with media present cannot be safely rebuilt.
                        with os.scandir(root_fd) as entries:
                            if any(entry.name not in {_OWNER, _LOCK} for entry in entries):
                                raise MediaLibraryError("The media index is missing; existing files were preserved")
                        self._items, self._pending = {}, {}
                        self._save_index(root_fd)
                    else:
                        self._load_index(payload)
                    if self._pending:
                        for record in self._pending.values():
                            self._discard_files(root_fd, record)
                        self._pending.clear()
                        self._save_index(root_fd)
                    self._prepared = True
                except BaseException:
                    if self._lock_fd == lock_fd:
                        self._lock_fd = None
                    os.close(lock_fd)
                    raise

    def close(self) -> None:
        """Release the root lock; partials remain registered for safe recovery."""
        with self._mutex:
            self._closed = True
            self._prepared = False
            if self._lock_fd is not None:
                os.close(self._lock_fd)
                self._lock_fd = None

    def __del__(self) -> None:
        fd = getattr(self, "_lock_fd", None)
        if fd is not None:
            with suppress(OSError):
                os.close(fd)

    def reserve_recording(self, device_id: str, kind: str, now: datetime | None = None) -> RecordingTicket:
        """Reserve an exclusive private partial MP4, absent from media listings."""
        if kind not in _KINDS:
            raise ValueError("Recording kind must be manual, motion, or person")
        with self._mutex:
            self._ensure_prepared()
            with self._open_root() as root_fd:
                return self._reserve(root_fd, _device_key(device_id), kind, "mp4", _utc(now))

    def complete_recording(self, ticket: RecordingTicket) -> MediaItem:
        """Commit a closed, nonempty partial without replacing an existing file."""
        with self._mutex:
            self._ensure_prepared()
            self._validate_ticket(ticket)
            record = self._pending.get(ticket.item.relative_path)
            if record is None:
                completed = self._items.get(ticket.item.relative_path)
                if completed is not None and self._same_item(completed.item, ticket.item):
                    with self._open_root() as root_fd:
                        info = self._media_stat(root_fd, completed, partial=False)
                        if info is not None:
                            return completed.item
                raise MediaLibraryError("The recording reservation is no longer active")
            if not self._same_item(record.item, ticket.item) or record.max_bytes != ticket.max_bytes:
                raise MediaLibraryError("The recording reservation does not match")
            with self._open_root() as root_fd, self._device_directory(root_fd, record.item.device_key) as device_fd:
                partial = _partial_name(record.item)
                final = record.item.relative_path.split("/", 1)[1]
                fd = self._open_owned(device_fd, partial, record)
                try:
                    info = os.fstat(fd)
                    if info.st_size <= 0:
                        raise MediaLibraryError("The recording is empty")
                    if info.st_size > record.max_bytes:
                        raise MediaStorageFullError("The recording exceeded its reserved size")
                    if _free_bytes(root_fd) < MIN_FREE_BYTES + _MAX_INDEX_BYTES:
                        raise MediaStorageFullError("The media free-space reserve has been reached")
                    os.fchmod(fd, 0o600)
                    os.fsync(fd)
                    # link() fails if final already exists, including for a symlink.
                    # It avoids rename() overwriting a file placed at that name.
                    os.link(partial, final, src_dir_fd=device_fd, dst_dir_fd=device_fd, follow_symlinks=False)
                    self._check_owned(os.stat(final, dir_fd=device_fd, follow_symlinks=False), record, links=2)
                    self._check_owned(os.stat(partial, dir_fd=device_fd, follow_symlinks=False), record, links=2)
                    os.unlink(partial, dir_fd=device_fd)
                    os.fsync(device_fd)
                finally:
                    os.close(fd)
                item = replace(record.item, size_bytes=info.st_size)
                self._items[item.relative_path] = replace(record, item=item)
                del self._pending[item.relative_path]
                try:
                    self._save_index(root_fd)
                except BaseException:
                    # The pending manifest still owns the final inode. Discard or
                    # a restart can remove it safely if registration failed.
                    del self._items[item.relative_path]
                    self._pending[item.relative_path] = record
                    raise
                return item

    def discard_recording(self, ticket: RecordingTicket) -> None:
        """Remove only this active ticket's owned partial/final crash remnants."""
        with self._mutex:
            self._ensure_prepared()
            self._validate_ticket(ticket)
            record = self._pending.get(ticket.item.relative_path)
            if record is None:
                return
            if not self._same_item(record.item, ticket.item) or record.max_bytes != ticket.max_bytes:
                raise MediaLibraryError("The recording reservation does not match")
            with self._open_root() as root_fd:
                self._discard_files(root_fd, record)
                del self._pending[record.item.relative_path]
                self._save_index(root_fd)

    def save_snapshot(self, device_id: str, data: bytes, now: datetime | None = None) -> MediaItem:
        """Atomically register already encoded JPEG bytes, bounded to 12 MiB."""
        if not isinstance(data, bytes) or not data:
            raise ValueError("Snapshot data must be nonempty bytes")
        if len(data) > MAX_SNAPSHOT_BYTES:
            raise MediaStorageFullError("Snapshot exceeds the size limit")
        with self._mutex:
            self._ensure_prepared()
            with self._open_root() as root_fd:
                ticket = self._reserve(root_fd, _device_key(device_id), "snapshot", "jpg", _utc(now), required_bytes=len(data))
            try:
                record = self._pending[ticket.item.relative_path]
                with self._open_root() as root_fd, self._device_directory(root_fd, record.item.device_key) as device_fd:
                    fd = self._open_owned(device_fd, _partial_name(record.item), record, flags=os.O_WRONLY)
                    try:
                        _write_all(fd, data)
                    finally:
                        os.close(fd)
                return self.complete_recording(ticket)
            except BaseException:
                with suppress(MediaLibraryError, OSError):
                    self.discard_recording(ticket)
                raise

    def purge_expired(self, now: datetime | None = None) -> int:
        """Delete registered regular files strictly older than five days.

        Unknown files, symlinks, hardlinks, replaced inodes, active reservations,
        and unrelated directories are preserved, even inside the private root.
        """
        cutoff = _utc(now) - RETENTION
        with self._mutex:
            self._ensure_prepared()
            removed = 0
            changed = False
            with self._open_root() as root_fd:
                for path, record in tuple(self._items.items()):
                    if record.item.created_at >= cutoff:
                        continue
                    try:
                        with self._device_directory(root_fd, record.item.device_key) as device_fd:
                            name = path.split("/", 1)[1]
                            try:
                                self._check_owned(os.stat(name, dir_fd=device_fd, follow_symlinks=False), record)
                            except FileNotFoundError:
                                pass
                            else:
                                os.unlink(name, dir_fd=device_fd)
                                os.fsync(device_fd)
                                removed += 1
                    except FileNotFoundError:
                        pass
                    except UnsafeMediaPathError:
                        continue
                    del self._items[path]
                    changed = True
                if changed:
                    self._save_index(root_fd)
            return removed

    def latest(self, device_id: str, extension: str = "mp4") -> MediaItem | None:
        if extension not in {"mp4", "jpg"}:
            raise ValueError("Media extension must be mp4 or jpg")
        key = _device_key(device_id)
        with self._mutex:
            self._ensure_prepared()
            with self._open_root() as root_fd:
                candidates = sorted(
                    (record for record in self._items.values() if record.item.device_key == key and record.item.relative_path.endswith(f".{extension}")),
                    key=lambda record: (record.item.created_at, record.item.relative_path), reverse=True,
                )
                for record in candidates:
                    if self._media_stat(root_fd, record, partial=False) is not None:
                        return record.item
            return None

    def stats(self) -> dict[str, int]:
        """Count only completed, still owned files, using their actual sizes."""
        with self._mutex:
            self._ensure_prepared()
            count = size = 0
            with self._open_root() as root_fd:
                for record in self._items.values():
                    if (info := self._media_stat(root_fd, record, partial=False)) is not None:
                        count += 1
                        size += info.st_size
            return {"count": count, "bytes": size}

    def _ensure_prepared(self) -> None:
        if self._closed:
            raise MediaLibraryError("The media library is closed")
        if not self._prepared:
            self.prepare()

    @contextmanager
    def _open_root(self) -> Iterator[int]:
        with _directory(self.root) as root_fd:
            info = os.fstat(root_fd)
            if (info.st_dev, info.st_ino) != self._root_identity:
                raise UnsafeMediaPathError("The media root has been replaced")
            yield root_fd

    @staticmethod
    @contextmanager
    def _device_directory(root_fd: int, key: str, *, create: bool = False) -> Iterator[int]:
        if _HEX.fullmatch(key) is None:
            raise UnsafeMediaPathError("Invalid media device directory")
        if create:
            with suppress(FileExistsError):
                os.mkdir(key, 0o700, dir_fd=root_fd)
        try:
            fd = os.open(key, _DIRECTORY_FLAGS, dir_fd=root_fd)
        except OSError as err:
            if err.errno in (errno.ELOOP, errno.ENOTDIR):
                raise UnsafeMediaPathError("Media device directories must not be symbolic links") from err
            raise
        try:
            if create:
                os.fchmod(fd, 0o700)
            yield fd
        finally:
            os.close(fd)

    def _reserve(self, root_fd: int, key: str, kind: str, extension: str, now: datetime, *, required_bytes: int = 1) -> RecordingTicket:
        if len(self._items) + len(self._pending) >= MAX_MEDIA_ITEMS or len(self._pending) >= MAX_PENDING_RECORDINGS:
            raise MediaStorageFullError("The media library item limit has been reached")
        limit = MAX_RECORDING_BYTES if extension == "mp4" else MAX_SNAPSHOT_BYTES
        max_bytes = min(limit, _free_bytes(root_fd) - MIN_FREE_BYTES - _MAX_INDEX_BYTES)
        if max_bytes < required_bytes:
            raise MediaStorageFullError("The media free-space reserve has been reached")
        stamp = f"{now.year:04d}{now.month:02d}{now.day:02d}T{now.hour:02d}{now.minute:02d}{now.second:02d}{now.microsecond:06d}Z"
        with self._device_directory(root_fd, key, create=True) as device_fd:
            for attempt in range(3):
                item = MediaItem(f"{key}/{stamp}_{uuid4().hex}.{extension}", now, kind, key)
                try:
                    fd = os.open(_partial_name(item), os.O_WRONLY | os.O_CREAT | os.O_EXCL | _FILE_FLAGS, 0o600, dir_fd=device_fd)
                except FileExistsError:
                    if attempt == 2:
                        raise MediaLibraryError("Could not allocate a unique media filename") from None
                    continue
                try:
                    os.fchmod(fd, 0o600)
                    info = os.fstat(fd)
                    record = _Record(item, info.st_dev, info.st_ino, max_bytes)
                    os.fsync(fd)
                finally:
                    os.close(fd)
                os.fsync(device_fd)
                break
        self._pending[item.relative_path] = record
        try:
            self._save_index(root_fd)
        except BaseException:
            del self._pending[item.relative_path]
            self._discard_files(root_fd, record)
            raise
        return RecordingTicket(self.root / key / _partial_name(item), item, max_bytes)

    @staticmethod
    def _check_owned(info: os.stat_result, record: _Record, *, links: int = 1) -> None:
        if (
            not stat.S_ISREG(info.st_mode) or info.st_nlink != links
            or info.st_dev != record.device or info.st_ino != record.inode
        ):
            raise UnsafeMediaPathError("The media path no longer identifies its owned regular file")

    @classmethod
    def _open_owned(cls, directory_fd: int, name: str, record: _Record, *, flags: int = os.O_RDONLY) -> int:
        try:
            fd = os.open(name, flags | _FILE_FLAGS, dir_fd=directory_fd)
        except OSError as err:
            if err.errno in (errno.ELOOP, errno.ENOTDIR):
                raise UnsafeMediaPathError("A media file must not be a symbolic link") from err
            raise
        try:
            cls._check_owned(os.fstat(fd), record)
        except BaseException:
            os.close(fd)
            raise
        return fd

    def _media_stat(self, root_fd: int, record: _Record, *, partial: bool) -> os.stat_result | None:
        try:
            with self._device_directory(root_fd, record.item.device_key) as device_fd:
                name = _partial_name(record.item) if partial else record.item.relative_path.split("/", 1)[1]
                info = os.stat(name, dir_fd=device_fd, follow_symlinks=False)
                self._check_owned(info, record)
                return info
        except (FileNotFoundError, UnsafeMediaPathError):
            return None

    def _discard_files(self, root_fd: int, record: _Record) -> None:
        """Also recover a crash between exclusive link and partial removal."""
        try:
            with self._device_directory(root_fd, record.item.device_key) as device_fd:
                names: list[tuple[str, os.stat_result]] = []
                for name in (_partial_name(record.item), record.item.relative_path.split("/", 1)[1]):
                    try:
                        info = os.stat(name, dir_fd=device_fd, follow_symlinks=False)
                    except FileNotFoundError:
                        continue
                    if stat.S_ISREG(info.st_mode) and info.st_dev == record.device and info.st_ino == record.inode:
                        names.append((name, info))
                # Refuse to unlink hardlinks unless both links are the exact
                # owned source/destination pair of an interrupted commit.
                if not names or any(info.st_nlink != len(names) for _, info in names):
                    return
                for name, _ in names:
                    os.unlink(name, dir_fd=device_fd)
                os.fsync(device_fd)
        except (FileNotFoundError, UnsafeMediaPathError):
            return

    @staticmethod
    def _same_item(first: MediaItem, second: MediaItem) -> bool:
        return replace(first, size_bytes=0) == replace(second, size_bytes=0)

    def _validate_ticket(self, ticket: RecordingTicket) -> None:
        if not isinstance(ticket, RecordingTicket) or not isinstance(ticket.item, MediaItem):
            raise MediaLibraryError("Invalid recording reservation")
        if _PATH.fullmatch(ticket.item.relative_path) is None or ticket.item.device_key != ticket.item.relative_path.split("/", 1)[0]:
            raise UnsafeMediaPathError("Invalid recording media path")
        expected = self.root / ticket.item.device_key / _partial_name(ticket.item)
        if ticket.path != expected:
            raise UnsafeMediaPathError("The recording path is outside this media reservation")

    @staticmethod
    def _encode_record(record: _Record) -> dict[str, Any]:
        return {
            "path": record.item.relative_path, "created_at": record.item.created_at.isoformat(),
            "kind": record.item.kind, "device_key": record.item.device_key,
            "size_bytes": record.item.size_bytes, "device": record.device,
            "inode": record.inode, "max_bytes": record.max_bytes,
        }

    def _load_index(self, payload: Any) -> None:
        if (
            not isinstance(payload, dict) or payload.get("format") != _FORMAT
            or payload.get("library_id") != self._library_id
            or not isinstance(payload.get("items"), list) or not isinstance(payload.get("pending"), list)
            or len(payload["items"]) + len(payload["pending"]) > MAX_MEDIA_ITEMS
            or len(payload["pending"]) > MAX_PENDING_RECORDINGS
        ):
            raise MediaLibraryError("The media index is invalid; existing files were preserved")
        items: dict[str, _Record] = {}
        pending: dict[str, _Record] = {}
        for category, target in (("items", items), ("pending", pending)):
            for value in payload[category]:
                try:
                    if not isinstance(value, dict):
                        raise ValueError
                    path = value["path"]
                    match = _PATH.fullmatch(path) if isinstance(path, str) else None
                    if match is None or value["device_key"] != match[1]:
                        raise ValueError
                    created_at = _utc(datetime.fromisoformat(value["created_at"]))
                    stamp = f"{created_at.year:04d}{created_at.month:02d}{created_at.day:02d}T{created_at.hour:02d}{created_at.minute:02d}{created_at.second:02d}{created_at.microsecond:06d}Z"
                    if match[2].split("_", 1)[0] != stamp:
                        raise ValueError
                    if value["kind"] not in (_KINDS if match[3] == "mp4" else {"snapshot"}):
                        raise ValueError
                    for field in ("size_bytes", "device", "inode", "max_bytes"):
                        if not isinstance(value[field], int) or isinstance(value[field], bool) or value[field] < 0:
                            raise ValueError
                    maximum = MAX_RECORDING_BYTES if match[3] == "mp4" else MAX_SNAPSHOT_BYTES
                    if not 0 < value["max_bytes"] <= maximum or value["size_bytes"] > value["max_bytes"]:
                        raise ValueError
                    if (category == "items" and value["size_bytes"] == 0) or (category == "pending" and value["size_bytes"] != 0):
                        raise ValueError
                    if path in items or path in pending:
                        raise ValueError
                    item = MediaItem(path, created_at, value["kind"], match[1], value["size_bytes"])
                    target[path] = _Record(item, value["device"], value["inode"], value["max_bytes"])
                except (KeyError, ValueError, TypeError, OverflowError) as err:
                    raise MediaLibraryError("The media index contains an invalid entry; existing files were preserved") from err
        self._items, self._pending = items, pending

    def _save_index(self, root_fd: int) -> None:
        data = json.dumps({
            "format": _FORMAT, "library_id": self._library_id,
            "items": [self._encode_record(record) for record in self._items.values()],
            "pending": [self._encode_record(record) for record in self._pending.values()],
        }, separators=(",", ":")).encode("utf-8")
        if len(data) > _MAX_INDEX_BYTES:
            raise MediaStorageFullError("The media index exceeds its size limit")
        try:
            current = os.stat(_INDEX, dir_fd=root_fd, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            if not stat.S_ISREG(current.st_mode) or current.st_nlink != 1:
                raise UnsafeMediaPathError("The media index must be a private regular file")
        name = f".index-{uuid4().hex}.tmp"
        fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _FILE_FLAGS, 0o600, dir_fd=root_fd)
        try:
            os.fchmod(fd, 0o600)
            _write_all(fd, data)
            os.fsync(fd)
            os.replace(name, _INDEX, src_dir_fd=root_fd, dst_dir_fd=root_fd)
            os.fsync(root_fd)
        finally:
            os.close(fd)
            with suppress(FileNotFoundError):
                os.unlink(name, dir_fd=root_fd)
