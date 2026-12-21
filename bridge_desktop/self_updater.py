"""桌面端专属安全更新检查与一键自更新器（严格绑定 SDAS123F/Gemini-Bridge-Desktop）。"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from urllib.parse import unquote, urlsplit
import zipfile
from typing import Any

from . import __desktop_repo__, __version__

DESKTOP_REPO_SLUG = __desktop_repo__
LATEST_RELEASE_API = f"https://api.github.com/repos/{DESKTOP_REPO_SLUG}/releases/latest"
LATEST_RELEASE_WEB = f"https://github.com/{DESKTOP_REPO_SLUG}/releases/latest"
RELEASES_PAGE_URL = f"https://github.com/{DESKTOP_REPO_SLUG}/releases"
ALLOWED_DOWNLOAD_PREFIXES = (
    f"https://github.com/{DESKTOP_REPO_SLUG}/releases/download/",
    f"https://github.com/{DESKTOP_REPO_SLUG}/archive/",
    f"https://api.github.com/repos/{DESKTOP_REPO_SLUG}/zipball/",
    f"https://codeload.github.com/{DESKTOP_REPO_SLUG}/",
)
ALLOWED_REDIRECT_PREFIXES = (
    "https://objects.githubusercontent.com/",
    "https://release-assets.githubusercontent.com/",
)

CACHE_TTL_SECONDS = 6 * 3600
MAX_UPDATE_ZIP_BYTES = 40 * 1024 * 1024
UPDATABLE_TOP_FILES = ("启动桌面灵动岛.bat", "README.md", "LICENSE")


def _validate_download_url(url: str) -> None:
    raw = str(url or "").strip()
    path = unquote(urlsplit(raw).path)
    if (
        not raw.startswith(ALLOWED_DOWNLOAD_PREFIXES)
        or "\\" in path
        or "%" in path
        or any(part in {".", ".."} for part in path.split("/"))
    ):
        raise ValueError(f"更新地址不在 {DESKTOP_REPO_SLUG} 白名单内。")


class _PinnedRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not newurl.startswith(ALLOWED_REDIRECT_PREFIXES):
            _validate_download_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def parse_version(raw: str | None) -> tuple[int, int, int, int, tuple]:
    """解析语义化版本号，确保 0.1.1 > 0.1.0-plus.1 > 0.1.0 > 0.1.0-rc1。"""
    cleaned = str(raw or "").strip().lstrip("vV")
    m = re.match(r"^(\d+)(?:\.(\d+))?(?:\.(\d+))?(?:-([0-9A-Za-z.-]+))?", cleaned)
    if not m:
        return (0, 0, 0, -9, ())
    major = int(m.group(1) or 0)
    minor = int(m.group(2) or 0)
    patch = int(m.group(3) or 0)
    suffix = (m.group(4) or "").strip()
    if not suffix:
        return (major, minor, patch, 0, ())
    parts = [(0, int(p)) if p.isdigit() else (1, p.lower()) for p in suffix.split(".") if p]
    if parts and parts[0] == (1, "plus"):
        return (major, minor, patch, 1, tuple(parts[1:]))
    return (major, minor, patch, -1, tuple(parts))


def compare_versions(a: str | None, b: str | None) -> int:
    pa, pb = parse_version(a), parse_version(b)
    return 1 if pa > pb else (-1 if pa < pb else 0)


def _detect_proxy_url() -> str | None:
    for env_key in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
        val = (os.environ.get(env_key) or "").strip()
        if val:
            return val
    if os.name == "nt":
        try:
            import winreg

            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Internet Settings",
            ) as key:
                enabled, _ = winreg.QueryValueEx(key, "ProxyEnable")
                server, _ = winreg.QueryValueEx(key, "ProxyServer")
                if int(enabled) == 1 and isinstance(server, str) and server.strip():
                    srv = server.strip()
                    if "=" in srv:
                        for seg in srv.split(";"):
                            if seg.lower().startswith(("https=", "http=")):
                                srv = seg.split("=", 1)[1].strip()
                                break
                    return srv if "://" in srv else f"http://{srv}"
        except OSError:
            pass
    return None


def _build_opener() -> urllib.request.OpenerDirector:
    proxy = _detect_proxy_url()
    if proxy and not proxy.lower().startswith("socks"):
        return urllib.request.build_opener(
            _PinnedRedirectHandler(),
            urllib.request.ProxyHandler({"http": proxy, "https": proxy}),
        )
    return urllib.request.build_opener(_PinnedRedirectHandler())


def _fetch_latest_release_via_web() -> dict[str, Any]:
    """当 api.github.com 因共享代理 IP 触发 HTTP 403 限流时，改走 github.com/releases/latest 302 跳转（无限流）。"""
    req = urllib.request.Request(
        LATEST_RELEASE_WEB,
        headers={
            "Accept": "text/html,application/xhtml+xml",
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Gemini-Bridge-Desktop/1.0",
        },
    )
    opener = _build_opener()
    # 普通网页跳转不受 _PinnedRedirectHandler 下载白名单限制，改用标准代理 opener
    proxy = _detect_proxy_url()
    if proxy and not proxy.lower().startswith("socks"):
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    else:
        opener = urllib.request.build_opener()
    with opener.open(req, timeout=12) as resp:
        final_url = str(resp.geturl() or "").strip()
    m = re.search(rf"https://github\.com/{re.escape(DESKTOP_REPO_SLUG)}/releases/tag/([^/?#]+)", final_url, flags=re.I)
    if not m:
        raise ValueError("未能从 GitHub Releases 页面解析最新版本号。")
    tag = unquote(m.group(1)).strip()
    ver = tag.lstrip("vV")
    return {
        "tag_name": tag,
        "name": f"Gemini Bridge Desktop {tag}",
        "html_url": f"https://github.com/{DESKTOP_REPO_SLUG}/releases/tag/{tag}",
        "body": "",
        "assets": [
            {
                "name": f"Gemini-Bridge-Desktop-{tag}.zip",
                "browser_download_url": f"https://github.com/{DESKTOP_REPO_SLUG}/releases/download/{tag}/Gemini-Bridge-Desktop-{tag}.zip",
            }
        ],
        "zipball_url": f"https://github.com/{DESKTOP_REPO_SLUG}/archive/refs/tags/{tag}.zip",
    }


def _fetch_latest_release_json() -> dict[str, Any]:
    req = urllib.request.Request(
        LATEST_RELEASE_API,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "Gemini-Bridge-Desktop-Updater/1.0",
        },
    )
    try:
        with _build_opener().open(req, timeout=12) as resp:
            return json.loads(resp.read(2 * 1024 * 1024).decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code in (403, 429):
            return _fetch_latest_release_via_web()
        raise


def _download_zip(url: str, dest_file: Path) -> None:
    _validate_download_url(url)
    req = urllib.request.Request(url, headers={"User-Agent": "Gemini-Bridge-Desktop-Updater/1.0"})
    total = 0
    with _build_opener().open(req, timeout=45) as resp, dest_file.open("wb") as out:
        while True:
            chunk = resp.read(65536)
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_UPDATE_ZIP_BYTES:
                raise ValueError("更新包体积超过 40 MiB 安全上限，已中止下载。")
            out.write(chunk)


def _read_cache(path: Path) -> dict[str, Any]:
    try:
        if path.is_file():
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                return raw
    except (OSError, ValueError):
        pass
    return {}


def _write_cache(path: Path, data: dict[str, Any]) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)
    except OSError:
        pass


def _pick_download_url(release: dict[str, Any]) -> str:
    assets = release.get("assets") or []
    if isinstance(assets, list):
        for asset in assets:
            if not isinstance(asset, dict):
                continue
            name = str(asset.get("name") or "").lower()
            dl = str(asset.get("browser_download_url") or "").strip()
            if name.endswith(".zip") and dl.startswith(ALLOWED_DOWNLOAD_PREFIXES):
                return dl
    zipball = str(release.get("zipball_url") or "").strip()
    if zipball.startswith(ALLOWED_DOWNLOAD_PREFIXES):
        return zipball
    return ""


def check_desktop_update(
    config_dir: Path | str,
    *,
    force: bool = False,
    current_version: str = __version__,
    fetcher=None,
) -> dict[str, Any]:
    """检查 SDAS123F/Gemini-Bridge-Desktop 最新发布，带 6 小时本地缓存。"""
    cfg_root = Path(config_dir)
    cache_path = cfg_root / "update-cache.json"
    now = time.time()

    if not force:
        cached = _read_cache(cache_path)
        checked_at = float(cached.get("checkedAt") or 0.0)
        if checked_at > 0 and (now - checked_at) < CACHE_TTL_SECONDS and cached.get("latestVersion"):
            latest = str(cached.get("latestVersion") or "")
            has_upd = compare_versions(latest, current_version) > 0
            return {
                **cached,
                "currentVersion": current_version,
                "hasUpdate": has_upd,
                "cached": True,
                "error": "",
            }

    try:
        release = (fetcher or _fetch_latest_release_json)()
        if not isinstance(release, dict):
            raise ValueError("GitHub 返回了无效的发布信息。")
        tag = str(release.get("tag_name") or "").strip()
        latest_ver = tag.lstrip("vV") or current_version
        dl_url = _pick_download_url(release)
        rel_url = str(release.get("html_url") or RELEASES_PAGE_URL).strip()
        if not rel_url.startswith(f"https://github.com/{DESKTOP_REPO_SLUG}/"):
            rel_url = RELEASES_PAGE_URL
        body = str(release.get("body") or "").strip()
        summary = body[:400] + ("…" if len(body) > 400 else "")
        has_upd = compare_versions(latest_ver, current_version) > 0
        result = {
            "repo": DESKTOP_REPO_SLUG,
            "currentVersion": current_version,
            "latestVersion": latest_ver,
            "tagName": tag or f"v{latest_ver}",
            "hasUpdate": has_upd,
            "downloadUrl": dl_url,
            "releaseUrl": rel_url,
            "releaseName": str(release.get("name") or f"v{latest_ver}").strip(),
            "notes": summary,
            "checkedAt": now,
            "cached": False,
            "error": "",
        }
        _write_cache(cache_path, result)
        return result
    except urllib.error.HTTPError as exc:
        msg = f"GitHub 接口返回 HTTP {exc.code}"
    except urllib.error.URLError as exc:
        msg = f"网络连接失败：{exc.reason}"
    except Exception as exc:
        msg = str(exc) or "检查更新失败"

    return {
        "repo": DESKTOP_REPO_SLUG,
        "currentVersion": current_version,
        "latestVersion": "",
        "tagName": "",
        "hasUpdate": False,
        "downloadUrl": "",
        "releaseUrl": RELEASES_PAGE_URL,
        "releaseName": "",
        "notes": "",
        "checkedAt": now,
        "cached": False,
        "error": msg,
    }


def _safe_extract_zip(zip_path: Path, dest_dir: Path) -> None:
    dest_resolved = dest_dir.resolve()
    with zipfile.ZipFile(zip_path, "r") as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            member_path = (dest_resolved / info.filename).resolve()
            try:
                member_path.relative_to(dest_resolved)
            except ValueError as exc:
                raise ValueError(f"检测到不安全的压缩包路径：{info.filename}") from exc
            member_path.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info, "r") as src, member_path.open("wb") as dst:
                shutil.copyfileobj(src, dst)


def _locate_package_root(extract_dir: Path) -> Path:
    if (extract_dir / "bridge_desktop" / "__init__.py").is_file():
        return extract_dir
    for child in sorted(extract_dir.iterdir()):
        if child.is_dir() and (child / "bridge_desktop" / "__init__.py").is_file():
            return child
    raise ValueError("更新包内未找到有效的 bridge_desktop 程序目录。")


def _read_version_from_init(init_py: Path) -> str:
    try:
        txt = init_py.read_text(encoding="utf-8", errors="ignore")
        m = re.search(r'__version__\s*=\s*["\']([^"\']+)["\']', txt)
        return m.group(1).strip() if m else ""
    except OSError:
        return ""


def get_install_root() -> Path:
    """返回当前运行的 Gemini Bridge Desktop 程序根目录。"""
    return Path(__file__).resolve().parent.parent


def apply_desktop_update(
    install_root: Path | str,
    download_url: str,
    *,
    downloader=None,
) -> dict[str, Any]:
    """安全下载并原地覆盖更新桌面灵动岛代码；任意阶段出错自动回滚，绝不触碰用户配置与记忆库。"""
    root = Path(install_root).resolve()
    pkg_dst = root / "bridge_desktop"
    if not (pkg_dst / "__init__.py").is_file():
        raise ValueError(f"目标目录不是有效的桌面灵动岛目录：{root}")

    if downloader is None:
        _validate_download_url(download_url)

    with tempfile.TemporaryDirectory(prefix="gb_desktop_upd_") as td:
        tmp_dir = Path(td)
        zip_file = tmp_dir / "update.zip"
        extract_dir = tmp_dir / "extracted"
        backup_dir = tmp_dir / "backup"
        extract_dir.mkdir()
        backup_dir.mkdir()

        if downloader is not None:
            downloader(download_url, zip_file)
        else:
            _download_zip(download_url, zip_file)

        _safe_extract_zip(zip_file, extract_dir)
        src_root = _locate_package_root(extract_dir)
        src_pkg = src_root / "bridge_desktop"
        new_ver = _read_version_from_init(src_pkg / "__init__.py") or "latest"

        # 1. 备份当前运行文件，便于失败时无损回滚
        shutil.copytree(pkg_dst, backup_dir / "bridge_desktop", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        backed_files: list[str] = []
        for fname in UPDATABLE_TOP_FILES:
            fp = root / fname
            if fp.is_file():
                shutil.copy2(fp, backup_dir / fname)
                backed_files.append(fname)

        # 2. 覆盖新代码（绝不碰 .git、config.json 或记忆库）
        try:
            for item in src_pkg.rglob("*"):
                if not item.is_file():
                    continue
                if "__pycache__" in item.parts or item.suffix.lower() in {".pyc", ".pyo"}:
                    continue
                rel = item.relative_to(src_pkg)
                target = pkg_dst / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(item, target)
            for fname in UPDATABLE_TOP_FILES:
                sfp = src_root / fname
                if sfp.is_file():
                    shutil.copy2(sfp, root / fname)
        except Exception as exc:
            # 自动回滚到升级前状态
            try:
                for bitem in (backup_dir / "bridge_desktop").rglob("*"):
                    if bitem.is_file():
                        rel = bitem.relative_to(backup_dir / "bridge_desktop")
                        dst = pkg_dst / rel
                        dst.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(bitem, dst)
                for fname in backed_files:
                    shutil.copy2(backup_dir / fname, root / fname)
            except Exception:
                pass
            raise RuntimeError(f"原地更新失败，已自动回滚：{exc}") from exc

    return {
        "updated": True,
        "version": new_ver,
        "installRoot": str(root),
    }


def relaunch_desktop_island(install_root: Path | str | None = None) -> bool:
    """在独立进程中延迟 0.8s 重新拉起新版桌面灵动岛（等待当前实例释放单实例互斥锁）。"""
    root = Path(install_root).resolve() if install_root else get_install_root()
    exe = sys.executable
    if os.name == "nt":
        pyw = Path(exe).with_name("pythonw.exe")
        if pyw.is_file():
            exe = str(pyw)
    code = (
        "import subprocess, sys, time; "
        "time.sleep(0.9); "
        f"subprocess.Popen([{exe!r}, '-m', 'bridge_desktop'], cwd={str(root)!r}, "
        "creationflags=getattr(subprocess, 'DETACHED_PROCESS', 0) | getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0))"
    )
    creationflags = (
        getattr(subprocess, "DETACHED_PROCESS", 0)
        | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        | getattr(subprocess, "CREATE_NO_WINDOW", 0)
    )
    try:
        subprocess.Popen([exe, "-c", code], cwd=str(root), creationflags=creationflags)
        return True
    except Exception:
        return False
