from __future__ import annotations

from typing import Any
from ..win32_dock import detect_windows_dark_mode


PALETTES: dict[str, dict[str, Any]] = {
    "light": {
        "bg": "#F7F8FC",
        "surface": "#FFFFFF",
        "surface_alt": "#EEF2FA",
        "border": "#D7DFEE",
        "border_rgb": (215, 223, 238),
        "ink": "#182033",
        "muted": "#5C6880",
        "accent": "#3367E8",
        "accent_hover": "#2553C7",
        "accent_soft": "#E8F0FE",
        "ok": "#189E5C",
        "ok_soft": "#E4F7ED",
        "warn": "#D97706",
        "warn_soft": "#FEF3C7",
        "danger": "#DC2626",
        "danger_soft": "#FEE2E2",
        "btn_bg": "#EEF2FA",
        "btn_hover": "#E0E7F5",
        "input_bg": "#FFFFFF",
        "dark": False,
    },
    "dark": {
        "bg": "#151923",
        "surface": "#1C2230",
        "surface_alt": "#242C3D",
        "border": "#2E384D",
        "border_rgb": (46, 56, 77),
        "ink": "#EEF2FA",
        "muted": "#9AA6BF",
        "accent": "#5B8CFF",
        "accent_hover": "#749EFF",
        "accent_soft": "#223152",
        "ok": "#34D399",
        "ok_soft": "#17362C",
        "warn": "#FBBF24",
        "warn_soft": "#3D3117",
        "danger": "#F87171",
        "danger_soft": "#3F1E22",
        "btn_bg": "#252E42",
        "btn_hover": "#303B54",
        "input_bg": "#11151F",
        "dark": True,
    },
}

def resolve_palette(theme_setting: str) -> dict[str, Any]:
    if theme_setting == "dark":
        return PALETTES["dark"]
    if theme_setting == "light":
        return PALETTES["light"]
    return PALETTES["dark"] if detect_windows_dark_mode() else PALETTES["light"]


def format_approval_risk(approval: dict[str, Any]) -> tuple[str, str]:
    action = str(approval.get("action") or "")
    impact = str(approval.get("impact") or "").lower()
    if impact in ("high", "critical") or action.startswith("machine_") or action in ("delete", "push", "power"):
        return "高权限操作", "danger"
    return "需要本机确认", "warn"


def summarize_tokens(activities: list[dict[str, Any]]) -> str:
    total = 0
    for item in activities:
        try:
            total += int(item.get("estTokens") or item.get("est_tokens") or 0)
        except (TypeError, ValueError):
            pass
    if total >= 1000:
        return f"{total / 1000:.1f}K"
    return str(total)


def format_tokens_short(n: int) -> str:
    val = max(0, int(n))
    if val >= 1_000_000:
        return f"{val / 1_000_000:.1f}M".replace(".0M", "M")
    if val >= 1000:
        return f"{val // 1000}K" if val >= 10_000 else f"{val / 1000:.1f}K"
    return str(val)


def compute_desktop_context_metrics(
    activities: list[dict[str, Any]],
    *,
    limit_tokens: int = 256000,
    baseline_seq: int = 0,
    base_tokens: int = 12000,
) -> dict[str, Any]:
    """基于本机 MCP 工具调用历史估算桌面端当前对话负载与警戒水位。"""
    lim = int(limit_tokens) if int(limit_tokens) in (128000, 256000, 1000000) else 256000
    tool_tokens = 0
    tool_calls = 0
    max_seq = int(baseline_seq or 0)
    for idx, item in enumerate(activities or []):
        try:
            seq_val = int(item.get("seq") or item.get("id_num") or 0)
        except (TypeError, ValueError):
            seq_val = 0
        if seq_val > max_seq:
            max_seq = seq_val
        if baseline_seq > 0 and seq_val > 0 and seq_val <= baseline_seq:
            continue
        if baseline_seq > 0 and seq_val == 0 and idx >= 0:
            continue
        tool_calls += 1
        try:
            t = int(item.get("estTokens") or item.get("est_tokens") or 0)
        except (TypeError, ValueError):
            t = 0
        tool_tokens += max(t, 450)
    total = int(base_tokens) + tool_tokens
    pct = min(100.0, (total / float(lim)) * 100.0)
    level = "danger" if pct >= 80.0 else ("warn" if pct >= 55.0 else "ok")
    return {
        "totalTokens": total,
        "baseTokens": int(base_tokens),
        "toolTokens": tool_tokens,
        "toolCalls": tool_calls,
        "limitTokens": lim,
        "pct": pct,
        "level": level,
        "maxSeq": max_seq,
    }
