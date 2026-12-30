"""独立内置浏览器一键管理（复用 <state_dir>/browser-profile 隔离 Profile，绝不触碰日常浏览器）。"""

from __future__ import annotations
from .state_io import clear_pending, cursor_state, publish_cookies, resource_lock

import json
import os
from pathlib import Path
import shutil
import subprocess
import time
from typing import Any

COOKIE_SYNC_FILE = "synced_cookies.json"
COOKIE_META_FILE = "cookies_sync_meta.json"
COOKIE_CLEAR_MARKER = "cookies_clear_marker.json"
CURSOR_SETTINGS_FILE = "cursor_settings.json"
from .safety import excluded_cookie_domain as _is_excluded_cookie_domain
_SAME_SITE_MAP = {
    "no_restriction": "None",
    "none": "None",
    "lax": "Lax",
    "strict": "Strict",
}


def _sanitize_cookie_item(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    name = raw.get("name")
    value = raw.get("value")
    domain = raw.get("domain")
    if not isinstance(name, str) or not name or not isinstance(value, str) or not isinstance(domain, str) or not domain:
        return None
    if _is_excluded_cookie_domain(domain):
        return None
    if len(name) > 512 or len(value) > 8192 or len(domain) > 512:
        return None
    path = raw.get("path") if isinstance(raw.get("path"), str) and raw.get("path") else "/"
    item: dict[str, Any] = {
        "name": name,
        "value": value,
        "domain": domain,
        "path": path[:512],
        "httpOnly": bool(raw.get("httpOnly", False)),
        "secure": bool(raw.get("secure", False)),
    }
    exp = raw.get("expires", raw.get("expirationDate"))
    if isinstance(exp, (int, float)) and not isinstance(exp, bool) and exp > 0:
        item["expires"] = float(exp)
    ss = str(raw.get("sameSite") or "").strip().lower()
    if ss in _SAME_SITE_MAP:
        mapped = _SAME_SITE_MAP[ss]
        if mapped == "None" and not item["secure"]:
            mapped = "Lax"
        item["sameSite"] = mapped
    return item


def read_cookie_source(path, clipboard_text, limit=8 * 1024 * 1024):
    if path is None:
        if len(clipboard_text) > limit:
            raise ValueError("Clipboard too large")
        return clipboard_text
    if path.stat().st_size > limit:
        raise ValueError("Cookie file too large")
    with path.open("rb") as source:
        data = source.read(limit + 1)
    if len(data) > limit:
        raise ValueError("Cookie file too large")
    return data.decode("utf-8-sig")


def parse_cookies_text(raw_text: str) -> tuple[list[dict[str, Any]], int]:
    """解析 JSON（Cookie-Editor / EditThisCookie）或 Netscape cookies.txt，自动过滤 Google 域名。"""
    text = str(raw_text or "").strip().lstrip("\ufeff")
    if not text:
        raise ValueError("导入内容为空。")

    raw_items: list[dict[str, Any]] = []
    if text.startswith("[") or text.startswith("{"):
        parsed = json.loads(text)
        if isinstance(parsed, dict) and isinstance(parsed.get("cookies"), list):
            raw_items = [x for x in parsed["cookies"] if isinstance(x, dict)]
        elif isinstance(parsed, list):
            raw_items = [x for x in parsed if isinstance(x, dict)]
        else:
            raise ValueError("JSON 格式应为 Cookie 数组或包含 cookies 字段的对象。")
    else:
        for line in text.splitlines():
            s = line.strip()
            if not s or (s.startswith("#") and not s.startswith("#HttpOnly_")):
                continue
            http_only = False
            if s.startswith("#HttpOnly_"):
                http_only = True
                s = s[len("#HttpOnly_"):]
            parts = s.split("\t")
            if len(parts) < 7:
                continue
            domain, _flag, path, secure_s, exp_s, name, value = parts[:7]
            try:
                exp_val = float(exp_s)
            except ValueError:
                exp_val = 0.0
            raw_items.append({
                "domain": domain,
                "path": path or "/",
                "secure": secure_s.upper() == "TRUE",
                "httpOnly": http_only,
                "expires": exp_val,
                "name": name,
                "value": value,
            })

    if not raw_items:
        raise ValueError("未识别到有效的 Cookie 条目（支持 JSON 或 Netscape cookies.txt）。")

    accepted: list[dict[str, Any]] = []
    skipped_google = 0
    for raw in raw_items:
        dom = str(raw.get("domain") or "")
        if _is_excluded_cookie_domain(dom):
            skipped_google += 1
            continue
        clean = _sanitize_cookie_item(raw)
        if clean is not None:
            accepted.append(clean)
            if len(accepted) >= 12000:
                break
    return accepted, skipped_google


def import_cookies_to_isolated_browser(state_dir: Path | str, raw_text: str) -> dict[str, Any]:
    """将合规清洗后的 Cookies 写入独立内置浏览器同步文件（与后端 agent_browser.py 原生互通，自动排除 Google）。"""
    accepted, skipped_google = parse_cookies_text(raw_text)
    if not accepted:
        raise ValueError(
            f"过滤掉 {skipped_google} 条 Google 域名后没有可导入的 Cookie。"
            if skipped_google
            else "没有有效的可导入 Cookie。"
        )
    pdir = browser_profile_dir(state_dir)
    pdir.mkdir(parents=True, exist_ok=True)
    synced_at = time.time()
    target_path = pdir / COOKIE_SYNC_FILE
    with resource_lock(target_path):
        publish_cookies(pdir, {"version": 1, "syncedAt": synced_at, "count": len(accepted), "cookies": accepted})
    return {
        "imported": len(accepted),
        "skippedGoogle": skipped_google,
        "profileDir": str(pdir),
    }


def browser_profile_dir(state_dir: Path | str) -> Path:
    """返回与 Gemini Bridge 后端 web 插件共用的独立内置浏览器 Profile 目录。"""
    return Path(state_dir).expanduser().resolve() / "browser-profile"


def get_cursor_trace_enabled(state_dir: Path | str) -> bool:
    """读取独立内置浏览器的 AI 鼠标轨迹开关（默认开启，与后端实时互通）。"""
    path = browser_profile_dir(state_dir) / CURSOR_SETTINGS_FILE
    return cursor_state(path)["cursorEnabled"]


def set_cursor_trace_enabled(state_dir: Path | str, enabled: bool) -> dict[str, Any]:
    """写入独立内置浏览器的 AI 鼠标轨迹开关（即时生效，无需重启后端）。"""
    pdir = browser_profile_dir(state_dir)
    pdir.mkdir(parents=True, exist_ok=True)
    path = pdir / CURSOR_SETTINGS_FILE
    result = cursor_state(path, enabled)
    return {**result, "enabled": enabled, "path": str(path)}


def find_chromium_executable() -> Path | None:
    """按环境变量 -> Chrome -> Edge -> Brave 顺序探测本机 Chromium 内核浏览器。"""
    env_bin = os.environ.get("GEMINI_BRIDGE_WEB_BROWSER_BIN", "").strip().strip('"')
    if env_bin:
        p = Path(env_bin)
        if p.is_file():
            return p

    local_app = os.environ.get("LOCALAPPDATA", "")
    prog_files = os.environ.get("ProgramFiles", r"C:\Program Files")
    prog_x86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
    candidates = [
        Path(prog_files) / "Google" / "Chrome" / "Application" / "chrome.exe",
        Path(prog_x86) / "Google" / "Chrome" / "Application" / "chrome.exe",
        Path(local_app) / "Google" / "Chrome" / "Application" / "chrome.exe",
        Path(prog_x86) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
        Path(prog_files) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
        Path(prog_files) / "BraveSoftware" / "Brave-Browser" / "Application" / "brave.exe",
    ]
    for cand in candidates:
        if cand.is_file():
            return cand

    for cmd in ("chrome", "msedge", "chromium", "google-chrome"):
        found = shutil.which(cmd)
        if found:
            return Path(found)
    return None


def get_isolated_browser_info(state_dir: Path | str) -> dict[str, Any]:
    """统计独立内置浏览器 Profile 状态（大小、是否已初始化、是否有登录态记录）。"""
    pdir = browser_profile_dir(state_dir)
    if not pdir.is_dir():
        return {
            "exists": False,
            "profileDir": str(pdir),
            "sizeMB": 0.0,
            "hasSyncedCookies": False,
            "hasLocalProfile": False,
        }

    total_bytes = 0
    file_count = 0
    try:
        for item in pdir.rglob("*"):
            if item.is_file():
                file_count += 1
                try:
                    total_bytes += item.stat().st_size
                except OSError:
                    pass
                if file_count >= 5000:
                    break
    except OSError:
        pass

    has_synced = False
    for meta_name in (COOKIE_META_FILE, COOKIE_SYNC_FILE):
        mp = pdir / meta_name
        if mp.is_file():
            try:
                raw = json.loads(mp.read_text(encoding="utf-8"))
                cnt = int(raw.get("count") or len(raw.get("cookies") or [])) if isinstance(raw, dict) else 0
                if cnt > 0:
                    has_synced = True
                    break
            except (OSError, ValueError):
                pass

    default_dir = pdir / "Default"
    has_local = default_dir.is_dir() and any(
        (default_dir / rel).exists()
        for rel in ("Network/Cookies", "Cookies", "Local Storage", "Preferences")
    )
    return {
        "exists": True,
        "profileDir": str(pdir),
        "sizeMB": round(total_bytes / (1024 * 1024), 1),
        "hasSyncedCookies": has_synced,
        "hasLocalProfile": has_local,
    }


def _ensure_welcome_page(profile_dir: Path) -> Path:
    """生成纯本地极简导航页，替代生硬的 about:blank 白屏。"""
    welcome = profile_dir / "welcome.html"
    html = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<title>Gemini Bridge 独立内置浏览器</title>
<style>
  * { box-sizing: border-box; }
  body {
    margin: 0; min-height: 100vh;
    font-family: "Microsoft YaHei UI", system-ui, sans-serif;
    background: #f6f7fa; color: #141821;
    display: flex; align-items: center; justify-content: center; padding: 32px;
  }
  .card {
    width: 100%; max-width: 680px; background: #ffffff;
    border: 1px solid #dde3ee; border-radius: 20px; padding: 36px 34px;
    box-shadow: 0 18px 48px rgba(15, 23, 42, 0.08);
  }
  .badge {
    display: inline-block; padding: 5px 14px; border-radius: 999px;
    background: #eff4ff; color: #2f66e8; font-size: 13px; font-weight: 700;
    margin-bottom: 14px;
  }
  h1 { margin: 0 0 10px; font-size: 28px; font-weight: 800; }
  p { margin: 0 0 22px; font-size: 15px; line-height: 1.7; color: #526075; }
  .grid { display: grid; grid-template-columns: repeat(3, 1fr); gap: 12px; margin-bottom: 24px; }
  a.site {
    display: block; text-decoration: none; color: #141821;
    background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 12px;
    padding: 14px 16px; transition: all .15s ease;
  }
  a.site:hover { border-color: #2f66e8; background: #eff4ff; transform: translateY(-1px); }
  .site-name { font-size: 15px; font-weight: 700; margin-bottom: 4px; }
  .site-url { font-size: 12px; color: #64748b; }
  .tip {
    background: #f8fafc; border-left: 3px solid #2f66e8; border-radius: 8px;
    padding: 12px 14px; font-size: 13px; line-height: 1.65; color: #475569;
  }
</style>
</head>
<body>
  <div class="card">
    <div class="badge">独立隔离环境</div>
    <h1>Gemini Bridge 内置浏览器</h1>
    <p>这是专供 AI 网页操作使用的独立浏览器窗口，与你日常使用的浏览器完全隔离。直接在上方地址栏输入网址，或点下方入口提前登录常用网站，关掉窗口后 AI 操作网页会自动保持登录态。</p>
    <div class="grid">
      <a class="site" href="https://www.bilibili.com"><div class="site-name">哔哩哔哩</div><div class="site-url">bilibili.com</div></a>
      <a class="site" href="https://github.com"><div class="site-name">GitHub</div><div class="site-url">github.com</div></a>
      <a class="site" href="https://www.zhihu.com"><div class="site-name">知乎</div><div class="site-url">zhihu.com</div></a>
      <a class="site" href="https://www.xiaohongshu.com"><div class="site-name">小红书</div><div class="site-url">xiaohongshu.com</div></a>
      <a class="site" href="https://weibo.com"><div class="site-name">微博</div><div class="site-url">weibo.com</div></a>
      <a class="site" href="https://www.bing.com"><div class="site-name">必应搜索</div><div class="site-url">bing.com</div></a>
    </div>
    <div class="tip">
      小提示：如需清除这里保存的全部登录状态，回到桌面灵动岛点击「⚙ 设置 → 清理登录态」即可一键清空，绝不影响日常浏览器。
    </div>
  </div>
</body>
</html>
"""
    try:
        welcome.write_text(html, encoding="utf-8")
    except OSError:
        pass
    return welcome


def open_isolated_browser(
    state_dir: Path | str,
    *,
    url: str = "",
    executable: Path | str | None = None,
    launcher=None,
) -> dict[str, Any]:
    """使用独立隔离的 browser-profile 启动可见浏览器窗口，方便用户提前手动登录常用网站。"""
    exe = Path(executable) if executable else find_chromium_executable()
    if exe is None or not exe.is_file():
        raise FileNotFoundError("未在本机找到 Chrome 或 Edge，请安装浏览器或设置 GEMINI_BRIDGE_WEB_BROWSER_BIN。")

    pdir = browser_profile_dir(state_dir)
    pdir.mkdir(parents=True, exist_ok=True)
    from urllib.parse import urlsplit
    if url and urlsplit(url.strip()).scheme not in ("http", "https"):
        raise ValueError("Expected http or https URL")
    target_url = str(url or "").strip()
    if not target_url:
        welcome = _ensure_welcome_page(pdir)
        target_url = welcome.as_uri() if welcome.is_file() else "chrome://newtab"

    cmd = [
        str(exe),
        f"--user-data-dir={pdir}",
        "--no-first-run",
        "--no-default-browser-check",
        target_url,
    ]
    if launcher is not None:
        launcher(cmd)
    else:
        creationflags = (
            getattr(subprocess, "DETACHED_PROCESS", 0)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        )
        import threading
        lease = resource_lock(pdir.parent / "browser-session", timeout=0)
        lease.__enter__()
        try:
            proc = subprocess.Popen(cmd, creationflags=creationflags)
        except BaseException:
            lease.__exit__(None, None, None)
            raise

        def release():
            try:
                proc.wait()
            finally:
                lease.__exit__(None, None, None)
        threading.Thread(target=release, daemon=True).start()

    return {
        "opened": True,
        "executable": str(exe),
        "profileDir": str(pdir),
    }


def clear_isolated_browser_state(state_dir: Path | str) -> dict[str, Any]:
    """安全清理独立内置浏览器的 Cookies 与本地登录态（严格限定在 browser-profile 内，绝不碰日常浏览器）。"""
    pdir = browser_profile_dir(state_dir)
    pdir.mkdir(parents=True, exist_ok=True)
    with resource_lock(pdir / COOKIE_SYNC_FILE):
        clear_pending(pdir)
        try:
            with resource_lock(pdir.parent / "browser-session", timeout=0):
                return _clear_profile_storage(pdir)
        except TimeoutError:
            return {"cleared": False, "pending": True, "locked": 1, "removed": 0, "profileDir": str(pdir)}


def _clear_profile_storage(pdir):
    pdir_resolved = pdir.resolve()

    removed = 0
    locked = 0

    def _safe_remove(target: Path) -> None:
        nonlocal removed, locked
        try:
            res = target.resolve()
            res.relative_to(pdir_resolved)
        except (OSError, ValueError):
            return
        if not res.exists():
            return
        try:
            if res.is_dir():
                shutil.rmtree(res)
            else:
                res.unlink()
            removed += 1
        except OSError:
            locked += 1


    # 2. 清理隔离 Profile 下的 Chromium Cookies / Local Storage / Session Storage / Sessions
    default_dir = pdir / "Default"
    if default_dir.is_dir():
        targets = [
            default_dir / "Network" / "Cookies",
            default_dir / "Network" / "Cookies-journal",
            default_dir / "Cookies",
            default_dir / "Cookies-journal",
            default_dir / "Local Storage",
            default_dir / "Session Storage",
            default_dir / "Sessions",
            default_dir / "IndexedDB",
        ]
        for t in targets:
            _safe_remove(t)

    return {
        "cleared": not locked,
        "pending": True,
        "removed": removed,
        "locked": locked,
        "profileDir": str(pdir),
    }
