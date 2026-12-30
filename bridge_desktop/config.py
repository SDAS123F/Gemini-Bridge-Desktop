"""本地偏好配置与状态路径管理（与网页端扩展完全解耦）。"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

DEFAULT_CONFIG: dict[str, Any] = {
    "connectorName": "Gemini Bridge",
    "dockPosition": "bottom",  # "bottom" | "top" | "floating"
    "autoHideWhenUnfocused": True,
    "alwaysOnTop": True,
    "theme": "auto",  # "auto" | "light" | "dark"
    "soundEnabled": True,
    "taskDoneSound": True,
    "autoCheckUpdates": True,
    "soundVolume": 80,
    "hotkeyEnabled": True,
    "hotkeyLabel": "Alt+Shift+G",
    "pasteDirectlyIntoGemini": True,
    "autoMentionEnabled": True,
    "autoMentionAllChats": False,
    "autoApproveAll": False,
    "contextLimitTokens": 256000,
    "offsetX": 0,
    "offsetY": 10,
    "floatingX": None,
    "floatingY": None,
    "bridgeStateDir": "",
}

VALID_DOCK_POSITIONS = ("bottom", "top", "floating")
VALID_THEMES = ("auto", "light", "dark")


def desktop_config_dir() -> Path:
    """返回桌面伴侣自身的独立配置目录，绝不污染网页端状态文件。"""
    override = os.environ.get("GEMINI_BRIDGE_DESKTOP_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    local_app = os.environ.get("LOCALAPPDATA", "").strip()
    if local_app:
        return Path(local_app) / "GeminiBridgeDesktop"
    return Path.home() / ".gemini" / "bridge_desktop"


def bridge_state_dir(custom_dir: str = "") -> Path:
    """定位本机已运行的 Gemini Bridge 状态目录（读取 control.sqlite3 与记忆库）。"""
    for candidate in (
        custom_dir.strip(),
        os.environ.get("GEMINI_BRIDGE_STATE_DIR", "").strip(),
    ):
        if candidate:
            return Path(candidate).expanduser()
    local_app = os.environ.get("LOCALAPPDATA", "").strip()
    if local_app:
        return Path(local_app) / "GeminiBridge"
    return Path.home() / ".gemini" / "bridge"


def sanitize_config(raw: Any) -> dict[str, Any]:
    """清洗并补全配置项，防止损坏的 JSON 导致启动失败。"""
    cfg = dict(DEFAULT_CONFIG)
    if not isinstance(raw, dict):
        return cfg

    name = str(raw.get("connectorName") or "").strip()
    if name:
        cfg["connectorName"] = name[:64]

    dock = str(raw.get("dockPosition") or "").strip().lower()
    if dock in VALID_DOCK_POSITIONS:
        cfg["dockPosition"] = dock

    theme = str(raw.get("theme") or "").strip().lower()
    if theme in VALID_THEMES:
        cfg["theme"] = theme

    for bool_key in (
        "autoHideWhenUnfocused",
        "alwaysOnTop",
        "soundEnabled",
        "taskDoneSound",
        "autoCheckUpdates",
        "hotkeyEnabled",
        "pasteDirectlyIntoGemini",
        "autoMentionEnabled",
        "autoMentionAllChats",
        "autoApproveAll",
    ):
        if isinstance(raw.get(bool_key), bool):
            cfg[bool_key] = raw[bool_key]

    try:
        vol = int(raw.get("soundVolume", cfg["soundVolume"]))
        cfg["soundVolume"] = max(0, min(100, vol))
    except (TypeError, ValueError):
        pass

    try:
        lim = int(raw.get("contextLimitTokens", cfg["contextLimitTokens"]))
        if lim in (128000, 256000, 1000000):
            cfg["contextLimitTokens"] = lim
    except (TypeError, ValueError):
        pass

    for int_key, lo, hi in (("offsetX", -1600, 1600), ("offsetY", -1200, 1200)):
        try:
            val = int(raw.get(int_key, cfg[int_key]))
            cfg[int_key] = max(lo, min(hi, val))
        except (TypeError, ValueError):
            pass

    for coord_key in ("floatingX", "floatingY"):
        val = raw.get(coord_key)
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            cfg[coord_key] = int(val)
        elif val is None:
            cfg[coord_key] = None

    state_override = str(raw.get("bridgeStateDir") or "").strip()
    cfg["bridgeStateDir"] = state_override
    leases = raw.get("autoPolicyLease")
    if isinstance(leases, list):
        cfg["autoPolicyLease"] = [p for p in leases if isinstance(p, dict)
            and type(p.get("revision")) is int and isinstance(p.get("projectId"), str)
            and isinstance(p.get("policy"), dict) and isinstance(p["policy"].get("connectionId"), str)]

    return cfg


def load_config(config_dir: Path | None = None) -> dict[str, Any]:
    """读取桌面伴侣配置；若不存在则返回安全默认值。"""
    root = config_dir or desktop_config_dir()
    path = root / "config.json"
    if not path.is_file():
        return dict(DEFAULT_CONFIG)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return dict(DEFAULT_CONFIG)
    return sanitize_config(data)


def save_config(cfg: dict[str, Any], config_dir: Path | None = None) -> dict[str, Any]:
    """原子写入桌面伴侣配置并返回清洗后的配置副本。"""
    root = config_dir or desktop_config_dir()
    root.mkdir(parents=True, exist_ok=True)
    clean = sanitize_config(cfg)
    path = root / "config.json"
    from .state_io import atomic_json, resource_lock
    with resource_lock(path):
        atomic_json(path, clean)
    return clean
