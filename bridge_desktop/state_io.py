"""Portable state contract. Keep identical in the backend and standalone companion."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import tempfile
import time
import uuid


@contextmanager
def resource_lock(path, timeout=3):
    """Lock a stable sibling inode across replace, never the service lifetime lock."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_name(path.name + ".lock").open("a+b") as fh:
        if os.name == "nt":
            import msvcrt
        else:
            import fcntl
        deadline = time.monotonic() + timeout
        while True:
            try:
                fh.seek(0)
                if os.name == "nt":
                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as exc:
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"State busy ({path.name})") from exc
                time.sleep(.015)
        yield  # Closing the handle releases the lock even on exceptions.


def read_state_json(path):
    """Retry transient sharing violations, never treat malformed data as missing."""
    for delay in (.01, .02, .04, None):
        try:
            with path.open("r", encoding="utf-8") as stream:
                return json.load(stream)
        except PermissionError:
            if delay is None:
                raise
            time.sleep(delay)


def replace(source, target):
    for delay in (.01, .02, .04, .08, .16, None):
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if delay is None:
                raise
            time.sleep(delay)


def atomic_json(path, data):
    """Caller holds resource_lock across the entire read/modify/write."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix="." + path.name + "-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            json.dump(data, out, ensure_ascii=False, indent=2, allow_nan=False)
            out.flush()
            os.fsync(out.fileno())
        replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def revision(path):
    try:
        s = path.stat()
        return f"{s.st_mtime_ns}-{s.st_size}-{s.st_ino}"
    except FileNotFoundError:
        return "missing"


def cursor_state(path, enabled=None):
    with resource_lock(path):
        if enabled is not None:
            if type(enabled) is not bool:
                raise ValueError("Expected boolean cursor setting")
            data = {"enabled": enabled, "revision": uuid.uuid4().hex, "updatedAt": time.time()}
            atomic_json(path, data)
        else:
            try:
                data = json.loads(path.read_text("utf-8"))
            except FileNotFoundError:
                data = {"enabled": True}
            if not isinstance(data, dict) or type(data.get("enabled")) is not bool:
                raise ValueError("Invalid cursor setting")
        return {"cursorEnabled": data["enabled"], "revision": data.get("revision", revision(path))}


def publish_cookies(profile, payload):
    """Publish under the cookie resource lock. Never cancel a pending clear."""
    batch = uuid.uuid4().hex
    marker = profile / "cookies_clear_marker.json"
    generation = json.loads(marker.read_text("utf-8")).get("generation") if marker.exists() else None
    meta = dict(payload, batchId=batch, generation=generation)
    meta.pop("cookies")
    atomic_json(profile / "synced_cookies.json", dict(meta, cookies=payload["cookies"]))
    atomic_json(profile / "cookies_sync_meta.json", dict(meta, status="pending"))


def clear_pending(profile):
    atomic_json(profile / "cookies_clear_marker.json", {"clearedAt": time.time(), "generation": uuid.uuid4().hex})
    for pattern in ("synced_cookies.json", "cookies_sync_meta.json", ".cookies_batch_*.jsonl",
                    ".import-*.json", ".synced_cookies*.tmp"):
        for path in profile.glob(pattern):
            path.unlink(missing_ok=True)
