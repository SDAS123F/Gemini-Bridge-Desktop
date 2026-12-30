"""Visual Attach protocol. Identical in the service and the standalone companion."""
from __future__ import annotations

import hashlib
import io
import logging
import math
import os
from pathlib import Path
import re
import stat
import time
import unicodedata

from .state_io import atomic_json, read_state_json, resource_lock

MAX_IMAGE_BYTES = 16 * 1024 * 1024
MAX_ITEMS = 16
FORMATS = {"png": "png", "jpeg": "jpg", "webp": "webp", "gif": "gif", "bmp": "bmp"}
FIELDS = ("connectionId", "sessionPath", "projectId", "tabKey", "source")
LOG = logging.getLogger(__name__)


def clean_label(value, length=80):
    text = "".join(" " if unicodedata.category(c).startswith("C") else c for c in str(value))
    return " ".join(text.split())[:length]


def channel(item):
    # A connector name may be shared by several clients. Never infer its host from tool_name.
    source = (item.get("source") or "").casefold()
    if "网页" in source or re.search(r"\b(web|browser|chrome|firefox)\b", source):
        return "web"
    if "桌面" in source or re.search(r"\bdesktop\b", source):
        return "desktop"
    return "unknown"


def group(item):
    return tuple(item.get(k) or "" for k in FIELDS)


def checked_path(value, *, directory=False):
    path = Path(value)
    if (not path.is_absolute() or ".." in path.parts or path.drive.startswith("\\\\")
            or any(":" in part or part.endswith((" ", ".")) for part in path.parts[1:])):
        raise ValueError("Unsafe visual path")
    for component in (*reversed(path.parents), path):
        info = component.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise ValueError("Visual path contains a reparse point")
    if not (stat.S_ISDIR if directory else stat.S_ISREG)(info.st_mode):
        raise ValueError("Unexpected visual file type")
    return path


def capture_dir(root, *, create=False):
    path = checked_path(root, directory=True) / "visual_captures"
    if create:
        path.mkdir(mode=0o700, exist_ok=True)
    return checked_path(path, directory=True)


def image_type(data):
    from PIL import Image
    if not 0 < len(data) <= MAX_IMAGE_BYTES:
        raise ValueError("Image size out of range")
    try:
        with Image.open(io.BytesIO(data), formats=[key.upper() for key in FORMATS]) as im:
            fmt = im.format.lower()
            if max(im.size) > 16384 or im.width * im.height > 32_000_000:
                raise ValueError("Image dimensions out of range")
            im.verify()
        with Image.open(io.BytesIO(data)) as im:
            im.load()
    except Exception as exc:
        raise ValueError("Invalid image") from exc
    return fmt


def identity(info):
    return [info.st_dev, info.st_ino, info.st_mtime_ns, info.st_size]


def inspect_file(value):
    path = checked_path(value)
    with path.open("rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= MAX_IMAGE_BYTES:
            raise ValueError("Image size out of range")
        data = stream.read(MAX_IMAGE_BYTES + 1)
    if len(data) != info.st_size or identity(info) != identity(checked_path(path).stat()):
        raise ValueError("Image changed")
    fmt = image_type(data)
    if path.suffix.lower() not in {"." + fmt, "." + FORMATS[fmt]}:
        raise ValueError("Image extension mismatch")
    return dict(path=str(path), bytes=len(data), mimeType="image/" + fmt,
                fileIdentity=identity(info), sha256=hashlib.sha256(data).hexdigest())


def proof(item):
    return {key: item.get(key) for key in ("path", "fileIdentity", "sha256", "bytes", "mimeType")}


def verify(root, item):
    path = Path(item["path"])
    if item.get("managedCapture") is True:
        if (path.parent != capture_dir(root)
                or not re.fullmatch(r"vq_[0-9a-f]{32}\.(png|jpg|webp|gif|bmp)", path.name)):
            raise ValueError("Invalid managed capture")
    elif item.get("managedCapture") is not False or path.is_relative_to(Path(root)):
        raise ValueError("Invalid original location")
    if any(item.get(k) != value for k, value in inspect_file(path).items()):
        raise ValueError("Image was replaced")
    return path


def queue_path(root):
    return checked_path(Path(root).absolute(), directory=True) / "visual_queue.json"


def _timestamp(value):
    return type(value) in (int, float) and 0 <= value < 2**53 and math.isfinite(value)


def _validate(doc):
    if (not isinstance(doc, dict) or type(doc.get("version")) is not int or doc["version"] != 1
            or not _timestamp(doc.get("updatedAt")) or not isinstance(doc.get("items"), list)
            or len(doc["items"]) > MAX_ITEMS):
        raise ValueError("Invalid visual queue")
    ids = set()
    for item in doc["items"]:
        if (not isinstance(item, dict) or not isinstance(item.get("id"), str) or not item["id"].strip()
                or item["id"] in ids or type(item.get("managedCapture")) is not bool
                or not isinstance(item.get("path"), str) or not Path(item["path"]).is_absolute()
                or type(item.get("bytes")) is not int or not 0 < item["bytes"] <= MAX_IMAGE_BYTES
                or item.get("status") not in ("pending","attaching","paste_requested","attached","failed","partial")
                or item.get("sourceKind", "screenshot") not in ("original", "optimized", "screenshot")
                or type(item.get("count", 1)) is not int or not 1 <= item.get("count", 1) <= 2**53
                or not _timestamp(item.get("createdAt"))
                or any(not _timestamp(item.get(k, 0)) for k in ("leaseUntil", "attachedAt"))
                or any(not isinstance(item.get(k, ""), str) for k in
                       ("tool", "label", "filename", "mimeType", "attempt", "connectionId",
                        "source", "projectId", "tabKey", "callId"))
                or not isinstance(item.get("sessionPath"), (str, type(None)))
                or any(type(item.get(k, False)) is not bool for k in ("draftWritten", "imageRequested"))
                or any(isinstance(x, str) and ("\0" in x or len(x) > 32767) for x in item.values())):
            raise ValueError("Invalid visual record")
        ids.add(item["id"])
        # Pre-upgrade rows are never silently trusted or deleted.
        if "fileIdentity" in item or "sha256" in item:
            fid = item.get("fileIdentity")
            if (not isinstance(fid, list) or len(fid) != 4 or any(type(x) is not int for x in fid)
                    or fid[-1] != item["bytes"] or not isinstance(item.get("sha256"), str)
                    or not re.fullmatch("[0-9a-f]{64}", item["sha256"])):
                raise ValueError("Invalid image identity")
    return doc["items"]


def load(path):
    try:
        checked_path(path)
    except FileNotFoundError:
        return []
    if path.stat().st_size > 2 * 1024 * 1024:
        raise ValueError("Visual queue too large")
    return _validate(read_state_json(path))


def save(path, items):
    doc = dict(version=1, updatedAt=time.time(), items=items)
    _validate(doc)
    atomic_json(path, doc)


def leased(item):
    return item.get("leaseUntil", 0) > time.time()


def registry(root):
    path = Path(root) / "visual_owners.json"
    try:
        owners = read_state_json(checked_path(path))
    except FileNotFoundError:
        owners = {}
    if not isinstance(owners, dict):
        raise ValueError("Invalid ownership registry")
    return path, owners


def unlink_verified(path, expected, digest):
    """On Windows delete the checked file by handle, never by a second path lookup."""
    if os.name != "nt":
        with checked_path(path).open("rb") as stream:
            if (identity(os.fstat(stream.fileno())) != expected
                    or hashlib.sha256(stream.read(MAX_IMAGE_BYTES + 1)).hexdigest() != digest
                    or identity(checked_path(path).stat()) != expected):
                raise ValueError("Image changed")
            path.unlink()
        return
    import ctypes
    import msvcrt
    from ctypes import wintypes as wt
    api = ctypes.WinDLL("kernel32", use_last_error=True)
    create = api.CreateFileW
    create.argtypes = (wt.LPCWSTR, wt.DWORD, wt.DWORD, wt.LPVOID, wt.DWORD, wt.DWORD, wt.HANDLE)
    create.restype = wt.HANDLE
    # DELETE | GENERIC_READ, exclusive, OPEN_EXISTING, FILE_FLAG_OPEN_REPARSE_POINT.
    handle = create(str(path), 0x80010000, 0, None, 3, 0x00200000, None)
    if handle == wt.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except BaseException:
        api.CloseHandle(wt.HANDLE(handle))
        raise
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if (identity(info) != expected or not stat.S_ISREG(info.st_mode)
                or hashlib.sha256(stream.read(MAX_IMAGE_BYTES + 1)).hexdigest() != digest):
            raise ValueError("Image changed")
        remove = wt.BOOL(True)
        if not api.SetFileInformationByHandle(wt.HANDLE(handle), 4, ctypes.byref(remove), ctypes.sizeof(remove)):
            raise ctypes.WinError(ctypes.get_last_error())


def cleanup(root, removed):
    """Called after publishing the queue. Only delete separately registered captures."""
    for item in removed:
        if item.get("managedCapture") is not True or leased(item):
            continue
        try:
            path = verify(root, item)
            q = queue_path(root)
            with resource_lock(q):
                ledger, owners = registry(root)
                if owners.get(item["id"]) != proof(item):
                    raise ValueError("Unverified ownership")
                if any(x.get("id") == item["id"] or Path(x["path"]) == path
                       or x.get("fileIdentity") == item["fileIdentity"] for x in load(q)):
                    continue
                if path.parent != capture_dir(root):
                    raise ValueError("Directory changed")
                unlink_verified(checked_path(path), item["fileIdentity"], item["sha256"])
                del owners[item["id"]]
                atomic_json(ledger, owners)
        except (ValueError, OSError, KeyError, TypeError):
            LOG.warning("Visual cleanup deferred: ownership or availability could not be confirmed")


def list_visual_items(root, *, limit=MAX_ITEMS):
    path = queue_path(root)
    with resource_lock(path):
        items = load(path)
        expired = [i for i in items if i["status"] == "attaching" and not leased(i)]
        if expired:
            for i in expired:
                i.update(status="partial", leaseUntil=0)
                i.pop("attempt", None)
            save(path, items)
        # Only ownership records absent from the live queue can be retried.
        live = {x["id"] for x in items}
        _, owners = registry(root)
        deferred = [dict(owner, id=k, managedCapture=True) for k, owner in owners.items()
                    if k not in live and isinstance(owner, dict)]
    cleanup(root, deferred[:3])
    valid = []
    for item in items:
        try:
            verify(root, item)
        except (OSError, ValueError, KeyError, TypeError):
            continue
        valid.append(item)
    return dict(items=valid[:max(1, min(MAX_ITEMS, limit))],
                pendingCount=sum(i["status"] != "attached" and channel(i) != "web" for i in valid))
