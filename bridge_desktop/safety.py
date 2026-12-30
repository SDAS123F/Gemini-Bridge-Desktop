"""Portable checks shared by the native host and browser import boundary."""
import re
from pathlib import Path

EXCLUDED_COOKIE_DOMAINS = (
    "google.com", "googleapis.com", "gstatic.com", "googleusercontent.com",
    "youtube.com", "withgoogle.com",
)


def excluded_cookie_domain(domain):
    if not isinstance(domain, str) or not domain or domain != domain.strip():
        return True
    host = domain.removeprefix(".").lower()
    if len(host) > 253 or not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", part)
                                  for part in host.split(".")):
        return True
    return any(host == d or host.endswith("." + d) for d in EXCLUDED_COOKIE_DOMAINS)


def checkpoint_path(directory, cid):
    if not isinstance(cid, str) or not re.fullmatch(r"CKPT-[a-zA-Z0-9_-]{1,64}", cid):
        raise ValueError("Invalid checkpoint ID")
    root = Path(directory).resolve()
    path = root / (cid + ".md")
    if path.is_symlink() or path.resolve().parent != root:
        raise ValueError("Invalid checkpoint path")
    return path
