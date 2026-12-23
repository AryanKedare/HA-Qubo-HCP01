"""Exercise real private storage and crash/retention boundaries without HA."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import importlib.util
import json
import os
from pathlib import Path
import stat
import sys

import pytest

# Load the HA-independent module without importing the integration package.
_PATH = Path(__file__).resolve().parents[1] / "custom_components/qubo_hcp01/media_library.py"
_SPEC = importlib.util.spec_from_file_location("qubo_local_media_test", _PATH)
storage = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = storage
_SPEC.loader.exec_module(storage)

NOW = datetime(2026, 12, 22, 12, 34, 56, 123456, tzinfo=timezone.utc)
JPEG = b"\xff\xd8\xffsmall-test-image\xff\xd9"


@pytest.fixture(autouse=True)
def enough_disk_space(monkeypatch):
    monkeypatch.setattr(storage, "_free_bytes", lambda _fd: storage.MIN_FREE_BYTES + 2 * 1024**3)


@pytest.fixture
def library(tmp_path):
    lib = storage.LocalMediaLibrary(tmp_path.resolve() / "qubo-media")
    lib.prepare()
    yield lib
    lib.close()


def clip(library, device="camera-private-id", kind="person", now=NOW, data=b"mp4-data"):
    ticket = library.reserve_recording(device, kind, now=now)
    ticket.path.write_bytes(data)
    return library.complete_recording(ticket)


def index(library):
    return json.loads((library.root / ".index.json").read_text())


def test_recording_is_private_and_invisible_until_atomic_completion(library):
    ticket = library.reserve_recording("camera-private-id", "motion", now=NOW)
    assert ticket.path.name.endswith(".partial.mp4")
    assert ticket.item.created_at == NOW
    assert ticket.item.kind == "motion"
    assert "camera-private-id" not in str(ticket.path)
    assert "camera-private-id" not in (library.root / ".index.json").read_text()
    assert len(ticket.item.device_key) == 64
    assert ticket.max_bytes == storage.MAX_RECORDING_BYTES
    assert library.stats() == {"count": 0, "bytes": 0}
    assert library.latest("camera-private-id") is None
    for path in (library.root, ticket.path.parent):
        assert stat.S_IMODE(path.stat().st_mode) == 0o700
    for path in (ticket.path, library.root / ".index.json", library.root / ".owner.json", library.root / ".lock"):
        assert stat.S_IMODE(path.stat().st_mode) == 0o600

    ticket.path.write_bytes(b"complete-mp4")
    item = library.complete_recording(ticket)
    assert not ticket.path.exists()
    assert (library.root / item.relative_path).read_bytes() == b"complete-mp4"
    assert item.size_bytes == len(b"complete-mp4")
    assert library.latest("camera-private-id") == item
    assert library.latest("different-camera") is None
    assert library.stats() == {"count": 1, "bytes": item.size_bytes}
    assert index(library)["pending"] == []
    assert len(index(library)["items"]) == 1
    assert library.complete_recording(ticket) == item  # A retry cannot duplicate it.
    library.discard_recording(ticket)  # Cleanup after success cannot remove the clip.
    assert (library.root / item.relative_path).is_file()


def test_snapshots_and_clips_have_separate_latest_items_and_utc_times(library):
    offset = timezone(timedelta(hours=5, minutes=30))
    photo = library.save_snapshot("cam", JPEG, now=NOW.astimezone(offset))
    first = clip(library, "cam", "manual", now=NOW)
    second = clip(library, "cam", "motion", now=NOW + timedelta(seconds=1))
    assert photo.created_at.tzinfo == timezone.utc
    assert photo.created_at == NOW
    assert photo.relative_path.endswith(".jpg")
    assert (library.root / photo.relative_path).read_bytes() == JPEG
    assert library.latest("cam", "jpg") == photo
    assert library.latest("cam") == second
    assert first.relative_path != second.relative_path
    assert library.stats() == {"count": 3, "bytes": len(JPEG) + first.size_bytes + second.size_bytes}


def test_five_day_retention_preserves_boundary_future_and_unregistered_files(library):
    expired = library.save_snapshot("cam", JPEG, now=NOW - timedelta(days=5, microseconds=1))
    boundary = clip(library, "cam", now=NOW - timedelta(days=5))
    recent = clip(library, "cam", now=NOW - timedelta(days=4))
    future = library.save_snapshot("cam", JPEG, now=NOW + timedelta(days=1))
    unrelated = library.root / expired.device_key / "manual-backup.mp4"
    unrelated.write_bytes(b"unrelated-backup")
    looks_owned = library.root / expired.device_key / "20000101T000000000000Z_11111111111111111111111111111111.mp4"
    looks_owned.write_bytes(b"not-in-the-index")
    foreign_root = library.root / "family-video.mp4"
    foreign_root.write_bytes(b"family")
    active = library.reserve_recording("cam", "motion", now=NOW - timedelta(days=9))
    active.path.write_bytes(b"still-active")

    assert library.purge_expired(now=NOW) == 1
    assert not (library.root / expired.relative_path).exists()
    for item in (boundary, recent, future):
        assert (library.root / item.relative_path).is_file()
    assert active.path.read_bytes() == b"still-active"
    assert unrelated.read_bytes() == b"unrelated-backup"
    assert looks_owned.read_bytes() == b"not-in-the-index"
    assert foreign_root.read_bytes() == b"family"
    assert library.purge_expired(now=NOW) == 0
    assert library.purge_expired(now=NOW + timedelta(microseconds=1)) == 1


def test_discard_is_idempotent_and_does_not_accept_an_outside_ticket(library, tmp_path):
    outside = tmp_path / "outside.mp4"
    outside.write_bytes(b"keep")
    ticket = library.reserve_recording("cam", "manual", now=NOW)
    ticket.path.write_bytes(b"partial")
    with pytest.raises(storage.UnsafeMediaPathError):
        library.discard_recording(replace(ticket, path=outside))
    with pytest.raises(storage.UnsafeMediaPathError):
        library.complete_recording(replace(ticket, item=replace(ticket.item, relative_path="../outside.mp4")))
    assert outside.read_bytes() == b"keep"
    assert ticket.path.is_file()
    library.discard_recording(ticket)
    library.discard_recording(ticket)
    assert not ticket.path.exists()
    assert index(library)["pending"] == []


def test_existing_destination_is_never_replaced_on_commit_or_discard(library):
    ticket = library.reserve_recording("cam", "manual", now=NOW)
    ticket.path.write_bytes(b"camera")
    final = library.root / ticket.item.relative_path
    final.write_bytes(b"somebody-else")
    with pytest.raises(FileExistsError):
        library.complete_recording(ticket)
    assert final.read_bytes() == b"somebody-else"
    library.discard_recording(ticket)
    assert not ticket.path.exists()
    assert final.read_bytes() == b"somebody-else"


def test_prepare_is_idempotent_and_a_second_owner_cannot_reap_live_partials(library):
    ticket = library.reserve_recording("cam", "manual", now=NOW)
    ticket.path.write_bytes(b"active")
    library.prepare()
    assert ticket.path.read_bytes() == b"active"
    competing = storage.LocalMediaLibrary(library.root)
    try:
        with pytest.raises(storage.MediaLibraryError, match="already in use"):
            competing.prepare()
    finally:
        competing.close()
    assert ticket.path.read_bytes() == b"active"
    assert library.complete_recording(ticket).size_bytes == len(b"active")


@pytest.mark.parametrize("with_final_link", [False, True])
def test_restart_removes_only_registered_orphan_partials(library, with_final_link):
    completed = clip(library, "cam")
    ticket = library.reserve_recording("cam", "motion", now=NOW)
    ticket.path.write_bytes(b"orphan")
    final = library.root / ticket.item.relative_path
    if with_final_link:
        os.link(ticket.path, final)
    unrelated = ticket.path.parent / "foreign.partial.mp4"
    unrelated.write_bytes(b"unrelated")
    library.close()
    restarted = storage.LocalMediaLibrary(library.root)
    try:
        restarted.prepare()
        assert not ticket.path.exists()
        assert not final.exists()
        assert unrelated.read_bytes() == b"unrelated"
        assert restarted.latest("cam") == completed
        assert index(restarted)["pending"] == []
    finally:
        restarted.close()


def test_failed_index_commit_can_be_discarded_without_listing_or_losing_foreign_files(library, monkeypatch):
    ticket = library.reserve_recording("cam", "manual", now=NOW)
    ticket.path.write_bytes(b"complete-media")
    original = (library.root / ".index.json").read_bytes()
    real_replace = os.replace

    def fail_index_replace(source, destination, **kwargs):
        if destination == ".index.json":
            raise OSError("simulated-index-failure")
        return real_replace(source, destination, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(storage.os, "replace", fail_index_replace)
        with pytest.raises(OSError, match="simulated-index-failure"):
            library.complete_recording(ticket)
    assert (library.root / ".index.json").read_bytes() == original
    assert library.stats() == {"count": 0, "bytes": 0}
    assert library.latest("cam") is None
    assert list(library.root.glob(".index-*.tmp")) == []
    final = library.root / ticket.item.relative_path
    assert final.read_bytes() == b"complete-media"
    library.discard_recording(ticket)
    assert not final.exists()
    assert index(library)["pending"] == []


def test_restart_recovers_a_final_file_after_failed_index_commit(library, monkeypatch):
    ticket = library.reserve_recording("cam", "manual", now=NOW)
    ticket.path.write_bytes(b"complete-media")
    with monkeypatch.context() as patch:
        patch.setattr(storage.os, "replace", lambda *args, **kwargs: (_ for _ in ()).throw(OSError("commit failed")))
        with pytest.raises(OSError):
            library.complete_recording(ticket)
    library.close()
    restarted = storage.LocalMediaLibrary(library.root)
    try:
        restarted.prepare()
        assert not (library.root / ticket.item.relative_path).exists()
        assert restarted.stats() == {"count": 0, "bytes": 0}
        assert index(restarted)["pending"] == []
    finally:
        restarted.close()


@pytest.mark.parametrize("field,value", [
    ("path", "../../outside.mp4"), ("path", "/etc/passwd"),
    ("device_key", "../outside"), ("created_at", "2026-12-22T12:34:56"),
    ("created_at", "2026-12-21T12:34:56.123456+00:00"),
    ("size_bytes", True), ("size_bytes", -1), ("max_bytes", 0),
    ("kind", "../../delete"), ("inode", "123"),
])
def test_invalid_manifest_entries_fail_closed_and_preserve_media(library, field, value):
    item = clip(library, "cam")
    payload = index(library)
    payload["items"][0][field] = value
    (library.root / ".index.json").write_text(json.dumps(payload))
    library.close()
    restarted = storage.LocalMediaLibrary(library.root)
    try:
        with pytest.raises(storage.MediaLibraryError):
            restarted.prepare()
        assert (library.root / item.relative_path).read_bytes() == b"mp4-data"
    finally:
        restarted.close()


@pytest.mark.parametrize("failure", ["invalid-json", "oversized", "wrong-owner", "missing-index"])
def test_bad_root_metadata_never_causes_media_to_be_adopted_or_deleted(library, failure):
    item = clip(library, "cam")
    index_path = library.root / ".index.json"
    if failure == "invalid-json":
        index_path.write_bytes(b"{truncated")
    elif failure == "oversized":
        index_path.write_bytes(b" " * (storage._MAX_INDEX_BYTES + 1))
    elif failure == "wrong-owner":
        payload = index(library)
        payload["library_id"] = "0" * 32
        index_path.write_text(json.dumps(payload))
    else:
        index_path.unlink()
    library.close()
    restarted = storage.LocalMediaLibrary(library.root)
    try:
        with pytest.raises(storage.MediaLibraryError):
            restarted.prepare()
        assert (library.root / item.relative_path).read_bytes() == b"mp4-data"
    finally:
        restarted.close()


def test_nonempty_foreign_directory_is_not_adopted(tmp_path):
    root = tmp_path.resolve() / "existing-media"
    root.mkdir()
    unrelated = root / "holiday.mp4"
    unrelated.write_bytes(b"holiday")
    library = storage.LocalMediaLibrary(root)
    try:
        with pytest.raises(storage.MediaLibraryError, match="nonempty"):
            library.prepare()
        assert unrelated.read_bytes() == b"holiday"
        assert sorted(path.name for path in root.iterdir()) == ["holiday.mp4"]
    finally:
        library.close()


@pytest.mark.parametrize("component", ["root", "ancestor"])
def test_root_and_parent_symlinks_are_rejected_without_writing_the_target(tmp_path, component):
    target = tmp_path.resolve() / "target"
    target.mkdir()
    link = tmp_path.resolve() / "alias"
    link.symlink_to(target, target_is_directory=True)
    root = link if component == "root" else link / "nested-media"
    library = storage.LocalMediaLibrary(root)
    try:
        with pytest.raises(storage.UnsafeMediaPathError):
            library.prepare()
        assert list(target.iterdir()) == []
        assert link.is_symlink()
    finally:
        library.close()


@pytest.mark.parametrize("metadata_name", [".owner.json", ".index.json", ".lock"])
def test_metadata_symlinks_are_rejected_and_preserved(library, tmp_path, metadata_name):
    target = tmp_path / "private-other-file"
    target.write_bytes(b"outside")
    path = library.root / metadata_name
    library.close()
    path.unlink()
    path.symlink_to(target)
    restarted = storage.LocalMediaLibrary(library.root)
    try:
        with pytest.raises(storage.UnsafeMediaPathError):
            restarted.prepare()
        assert path.is_symlink()
        assert target.read_bytes() == b"outside"
    finally:
        restarted.close()


def test_retention_and_listings_preserve_file_symlinks_and_their_targets(library, tmp_path):
    item = clip(library, "cam", now=NOW - timedelta(days=6))
    owned_path = library.root / item.relative_path
    original = tmp_path / "moved-owned-file"
    owned_path.rename(original)
    outside = tmp_path / "family-video.mp4"
    outside.write_bytes(b"family")
    owned_path.symlink_to(outside)
    assert library.purge_expired(now=NOW) == 0
    assert owned_path.is_symlink()
    assert outside.read_bytes() == b"family"
    assert original.read_bytes() == b"mp4-data"
    assert library.latest("cam") is None
    assert library.stats() == {"count": 0, "bytes": 0}


def test_retention_preserves_a_replaced_regular_file_and_external_hardlinks(library, tmp_path):
    first = clip(library, "first", now=NOW - timedelta(days=6))
    first_path = library.root / first.relative_path
    first_path.rename(tmp_path / "first-original")
    first_path.write_bytes(b"foreign-replacement")
    second = clip(library, "second", now=NOW - timedelta(days=6))
    second_path = library.root / second.relative_path
    outside_link = tmp_path / "external-hardlink.mp4"
    os.link(second_path, outside_link)
    assert library.purge_expired(now=NOW) == 0
    assert first_path.read_bytes() == b"foreign-replacement"
    assert second_path.read_bytes() == outside_link.read_bytes() == b"mp4-data"
    assert library.stats() == {"count": 0, "bytes": 0}


def test_retention_never_traverses_a_replaced_device_directory(library, tmp_path):
    item = clip(library, "cam", now=NOW - timedelta(days=6))
    device_dir = library.root / item.device_key
    original_dir = tmp_path / "moved-device"
    device_dir.rename(original_dir)
    target = tmp_path / "other-device"
    target.mkdir()
    outside = target / Path(item.relative_path).name
    outside.write_bytes(b"unrelated")
    device_dir.symlink_to(target, target_is_directory=True)
    assert library.purge_expired(now=NOW) == 0
    assert device_dir.is_symlink()
    assert outside.read_bytes() == b"unrelated"
    assert (original_dir / Path(item.relative_path).name).read_bytes() == b"mp4-data"


def test_orphan_cleanup_preserves_replaced_partials_and_foreign_hardlinks(library, tmp_path):
    linked = library.reserve_recording("first", "motion", now=NOW)
    linked.path.write_bytes(b"linked")
    outside_link = tmp_path / "external-link.mp4"
    os.link(linked.path, outside_link)
    replaced = library.reserve_recording("second", "motion", now=NOW)
    replaced.path.rename(tmp_path / "original-partial")
    outside = tmp_path / "outside-recording.mp4"
    outside.write_bytes(b"outside")
    replaced.path.symlink_to(outside)
    library.close()
    restarted = storage.LocalMediaLibrary(library.root)
    try:
        restarted.prepare()
        assert linked.path.read_bytes() == outside_link.read_bytes() == b"linked"
        assert replaced.path.is_symlink()
        assert outside.read_bytes() == b"outside"
        assert index(restarted)["pending"] == []
    finally:
        restarted.close()


def test_disk_reserve_limits_recorders_and_prevents_snapshot_allocation(library, monkeypatch):
    available = storage.MIN_FREE_BYTES + storage._MAX_INDEX_BYTES + 1024
    monkeypatch.setattr(storage, "_free_bytes", lambda _fd: available)
    ticket = library.reserve_recording("cam", "manual", now=NOW)
    assert ticket.max_bytes == 1024
    ticket.path.write_bytes(b"x" * 1025)
    with pytest.raises(storage.MediaStorageFullError, match="reserved size"):
        library.complete_recording(ticket)
    library.discard_recording(ticket)
    monkeypatch.setattr(storage, "_free_bytes", lambda _fd: storage.MIN_FREE_BYTES)
    with pytest.raises(storage.MediaStorageFullError, match="free-space"):
        library.reserve_recording("cam", "person", now=NOW)
    with pytest.raises(storage.MediaStorageFullError, match="free-space"):
        library.save_snapshot("cam", JPEG, now=NOW)
    assert library.stats() == {"count": 0, "bytes": 0}
    assert index(library)["pending"] == []
    assert not list(library.root.rglob("*.partial.*"))


def test_empty_and_low_space_recordings_cannot_be_registered(library, monkeypatch):
    ticket = library.reserve_recording("cam", "manual", now=NOW)
    with pytest.raises(storage.MediaLibraryError, match="empty"):
        library.complete_recording(ticket)
    ticket.path.write_bytes(b"clip")
    monkeypatch.setattr(storage, "_free_bytes", lambda _fd: storage.MIN_FREE_BYTES - 1)
    with pytest.raises(storage.MediaStorageFullError):
        library.complete_recording(ticket)
    assert library.latest("cam") is None
    library.discard_recording(ticket)


def test_item_and_snapshot_limits_fail_without_partial_leaks(library, monkeypatch):
    monkeypatch.setattr(storage, "MAX_MEDIA_ITEMS", 2)
    library.save_snapshot("cam", JPEG, now=NOW)
    library.save_snapshot("cam", JPEG, now=NOW)
    with pytest.raises(storage.MediaStorageFullError, match="item limit"):
        library.reserve_recording("cam", "motion", now=NOW)
    with pytest.raises(storage.MediaStorageFullError, match="size limit"):
        library.save_snapshot("cam", b"x" * (storage.MAX_SNAPSHOT_BYTES + 1), now=NOW)
    assert library.stats()["count"] == 2
    assert index(library)["pending"] == []


def test_too_large_manifest_rolls_back_a_new_reservation(library, monkeypatch):
    before = (library.root / ".index.json").read_bytes()
    monkeypatch.setattr(storage, "_MAX_INDEX_BYTES", len(before) + 10)
    with pytest.raises(storage.MediaStorageFullError, match="index"):
        library.reserve_recording("cam", "manual", now=NOW)
    assert (library.root / ".index.json").read_bytes() == before
    assert not list(library.root.rglob("*.partial.mp4"))


def test_concurrent_executor_jobs_keep_all_registered_items(library):
    def store(index):
        return library.save_snapshot("cam", JPEG + str(index).encode(), now=NOW + timedelta(seconds=index))

    with ThreadPoolExecutor(max_workers=8) as executor:
        items = list(executor.map(store, range(16)))
    assert library.stats() == {"count": 16, "bytes": sum(item.size_bytes for item in items)}
    assert library.latest("cam", "jpg") == items[-1]
    assert len(index(library)["items"]) == 16


def test_invalid_input_and_closed_instances_do_not_mutate_storage(library):
    with pytest.raises(ValueError):
        library.reserve_recording("cam", "../../remove", now=NOW)
    with pytest.raises(ValueError):
        library.save_snapshot("cam", b"", now=NOW)
    with pytest.raises(ValueError):
        library.reserve_recording("cam", "manual", now=NOW.replace(tzinfo=None))
    with pytest.raises(ValueError):
        library.purge_expired(now=NOW.replace(tzinfo=None))
    with pytest.raises(ValueError):
        library.latest("cam", "../mp4")
    with pytest.raises(storage.UnsafeMediaPathError):
        storage.LocalMediaLibrary(library.root / ".." / "other")
    assert library.stats() == {"count": 0, "bytes": 0}
    library.close()
    library.close()
    with pytest.raises(storage.MediaLibraryError, match="closed"):
        library.save_snapshot("cam", JPEG, now=NOW)

