"""Gemini 桌面端无侵入「自动添加 @Gemini Bridge」守望器。

技术与安全边界：
1. 仅通过 Windows 标准只读 UI Automation（UIAutomationCore.dll）读取当前焦点输入框的
   ql-blank 空框状态、对话路径与「Stop response」生成状态；绝不注入 Gemini.exe、绝不修改
   app.asar、绝不开启远程调试端口、绝不通过 UIA 自动点击任何官方按钮。
2. 自动补挂前缀时直接通过 Win32 SendInput(KEYEVENTF_UNICODE) 键入，完全不覆写系统剪贴板，
   绝不自动按回车发送消息。
3. 内置防打扰状态机：识别用户手动退格删除刚补上的 @ 前缀后立即静默退避，直到发送新消息、
   切换对话或用户再次点击「⚡ 贴 @」才恢复自动续挂。
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import json
from pathlib import Path
import threading
import time
from typing import Callable
import uuid

from .win32_dock import INPUT_LOCK, IS_WINDOWS, target_is_foreground, _send_unicode_text, _wait_modifiers_released

COINIT_MULTITHREADED = 0x0
CLSCTX_INPROC_SERVER = 0x1
VT_I4 = 3
VT_BSTR = 8
UIA_CONTROL_TYPE_PROP = 30003
UIA_NAME_PROP = 30005
UIA_EDIT_CONTROL_TYPE = 50004
UIA_BUTTON_CONTROL_TYPE = 50000
UIA_RADIO_CONTROL_TYPE = 50013
UIA_TABITEM_CONTROL_TYPE = 50019
UIA_DOCUMENT_CONTROL_TYPE = 50030
UIA_INVOKE_PATTERN_ID = 10000
UIA_VALUE_PATTERN_ID = 10002
UIA_SELECTION_ITEM_PATTERN_ID = 10010
UIA_TOGGLE_PATTERN_ID = 10015
TREE_SCOPE_DESCENDANTS = 4

MAX_ACTIVATED_CHATS = 80
AUTO_INJECT_COOLDOWN_SEC = 1.8


def normalize_chat_key(raw_url: str) -> str:
    """将 Gemini 对话 URL 归一化为稳定会话键（仅保留路径，如 /app/xxxx）。"""
    text = str(raw_url or "").strip()
    if not text:
        return ""
    # 去掉协议、域名与查询参数
    if "://" in text:
        after = text.split("://", 1)[1]
        slash = after.find("/")
        text = after[slash:] if slash >= 0 else "/"
    text = text.split("?", 1)[0].split("#", 1)[0].rstrip("/")
    if not text:
        return "/"
    return text.lower()


def is_persistent_chat_key(chat_key: str) -> bool:
    """判断是否为具体历史/进行中对话（而非空白 /app 首页）。"""
    k = normalize_chat_key(chat_key)
    return k.startswith("/app/") and len(k) > len("/app/")


def is_new_chat_home_key(chat_key: str) -> bool:
    """判断是否为空白新对话首页（如 /、/app、/u/0/app）。"""
    k = normalize_chat_key(chat_key)
    if k in ("/", "/app"):
        return True
    parts = [p for p in k.split("/") if p]
    return len(parts) == 3 and parts[0] == "u" and parts[1].isdigit() and parts[2] == "app"


@dataclass
class ComposerSnapshot:
    """单次只读 UIA 采样结果。"""

    available: bool = False
    chat_key: str = ""
    editor_found: bool = False
    editor_focused: bool = False
    editor_blank: bool = False
    editor_text: str = ""
    has_mention: bool = False
    is_generating: bool = False


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


class _VARIANT(ctypes.Structure):
    _fields_ = [
        ("vt", wintypes.USHORT),
        ("wReserved1", wintypes.WORD),
        ("wReserved2", wintypes.WORD),
        ("wReserved3", wintypes.WORD),
        ("val", ctypes.c_longlong),
        ("pad", ctypes.c_longlong),
    ]


def _make_guid(guid_str: str) -> _GUID:
    u = uuid.UUID(guid_str)
    g = _GUID()
    g.Data1, g.Data2, g.Data3 = u.fields[0], u.fields[1], u.fields[2]
    tail = u.bytes_le[8:]
    for i in range(8):
        g.Data4[i] = tail[i]
    return g


if IS_WINDOWS:
    _ole32 = ctypes.windll.ole32
    _oleaut32 = ctypes.windll.oleaut32
    _oleaut32.SysAllocString.argtypes = [ctypes.c_wchar_p]
    _oleaut32.SysAllocString.restype = ctypes.c_void_p
    _oleaut32.SysFreeString.argtypes = [ctypes.c_void_p]
    _oleaut32.SysFreeString.restype = None
    _CLSID_CUIAutomation = _make_guid("{ff48dba4-60ef-4201-aa87-54103eef594e}")
    _IID_IUIAutomation = _make_guid("{30cbe57d-d9d0-452a-ab13-7ac5ac4825ee}")
else:  # pragma: no cover
    _ole32 = _oleaut32 = None
    _CLSID_CUIAutomation = _IID_IUIAutomation = None


def _vtable_call(obj_ptr: int, index: int, restype, *argtypes):
    vtbl = ctypes.cast(obj_ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
    proto = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)
    return proto(vtbl[index])


def _com_release(ptr: int | None) -> None:
    if ptr:
        try:
            _vtable_call(ptr, 2, wintypes.ULONG)(ptr)
        except Exception:
            pass


def _bstr_to_str(ptr: int | None) -> str:
    if not ptr:
        return ""
    try:
        return ctypes.wstring_at(ptr)
    finally:
        try:
            _oleaut32.SysFreeString(ptr)
        except Exception:
            pass


class WindowsUIAProbe:
    """线程局部只读 Windows UI Automation 探针（零外部依赖）。"""

    def __init__(self) -> None:
        self._com_inited = False
        self._uia: int = 0
        self._cond_edit: int = 0
        self._cond_doc: int = 0
        self._cond_stops: list[int] = []

    def init_thread(self) -> bool:
        if not IS_WINDOWS:
            return False
        if self._uia:
            return True
        try:
            hr_init = _ole32.CoInitializeEx(None, COINIT_MULTITHREADED)
            self._com_inited = hr_init in (0, 1)  # S_OK or S_FALSE
            uia = ctypes.c_void_p()
            hr = _ole32.CoCreateInstance(
                ctypes.byref(_CLSID_CUIAutomation),
                None,
                CLSCTX_INPROC_SERVER,
                ctypes.byref(_IID_IUIAutomation),
                ctypes.byref(uia),
            )
            if hr != 0 or not uia.value:
                self.close_thread()
                return False
            self._uia = int(uia.value)
            self._cond_edit = self._create_int_cond(UIA_CONTROL_TYPE_PROP, UIA_EDIT_CONTROL_TYPE)
            self._cond_doc = self._create_int_cond(UIA_CONTROL_TYPE_PROP, UIA_DOCUMENT_CONTROL_TYPE)
            for label in ("Stop response", "停止回答", "停止生成"):
                c = self._create_str_cond(UIA_NAME_PROP, label)
                if c:
                    self._cond_stops.append(c)
            if not (self._cond_edit and self._cond_doc):
                self.close_thread()
                return False
            return True
        except Exception:
            self.close_thread()
            return False

    def _create_int_cond(self, prop_id: int, value: int) -> int:
        v = _VARIANT()
        v.vt = VT_I4
        v.val = value
        out = ctypes.c_void_p()
        hr = _vtable_call(self._uia, 23, ctypes.c_long, ctypes.c_int, _VARIANT, ctypes.POINTER(ctypes.c_void_p))(
            self._uia, prop_id, v, ctypes.byref(out)
        )
        return int(out.value) if hr == 0 and out.value else 0

    def _create_str_cond(self, prop_id: int, value: str) -> int:
        bstr = _oleaut32.SysAllocString(value)
        if not bstr:
            return 0
        try:
            v = _VARIANT()
            v.vt = VT_BSTR
            v.val = int(bstr)
            out = ctypes.c_void_p()
            hr = _vtable_call(self._uia, 23, ctypes.c_long, ctypes.c_int, _VARIANT, ctypes.POINTER(ctypes.c_void_p))(
                self._uia, prop_id, v, ctypes.byref(out)
            )
            return int(out.value) if hr == 0 and out.value else 0
        finally:
            _oleaut32.SysFreeString(bstr)

    def _get_value_pattern_text(self, el_ptr: int) -> str:
        vp = ctypes.c_void_p()
        hr = _vtable_call(el_ptr, 16, ctypes.c_long, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p))(
            el_ptr, UIA_VALUE_PATTERN_ID, ctypes.byref(vp)
        )
        if hr != 0 or not vp.value:
            return ""
        try:
            vb = ctypes.c_void_p()
            hr2 = _vtable_call(vp.value, 4, ctypes.c_long, ctypes.POINTER(ctypes.c_void_p))(vp.value, ctypes.byref(vb))
            return _bstr_to_str(vb.value) if hr2 == 0 else ""
        finally:
            _com_release(vp.value)

    def _find_first(self, root_el: int, cond_ptr: int) -> int:
        if not root_el or not cond_ptr:
            return 0
        found = ctypes.c_void_p()
        hr = _vtable_call(
            root_el, 5, ctypes.c_long, ctypes.c_int, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)
        )(root_el, TREE_SCOPE_DESCENDANTS, cond_ptr, ctypes.byref(found))
        return int(found.value) if hr == 0 and found.value else 0

    def probe(self, hwnd: int, connector_name: str) -> ComposerSnapshot:
        if not IS_WINDOWS or not hwnd:
            return ComposerSnapshot(available=False)
        if not self._uia and not self.init_thread():
            return ComposerSnapshot(available=False)

        root_el_ptr = ctypes.c_void_p()
        try:
            hr = _vtable_call(self._uia, 6, ctypes.c_long, wintypes.HWND, ctypes.POINTER(ctypes.c_void_p))(
                self._uia, wintypes.HWND(hwnd), ctypes.byref(root_el_ptr)
            )
            if hr != 0 or not root_el_ptr.value:
                return ComposerSnapshot(available=False)
            root_el = int(root_el_ptr.value)
        except Exception:
            return ComposerSnapshot(available=False)

        try:
            chat_key = ""
            doc_el = self._find_first(root_el, self._cond_doc)
            if doc_el:
                try:
                    chat_key = normalize_chat_key(self._get_value_pattern_text(doc_el))
                finally:
                    _com_release(doc_el)

            edit_el = self._find_first(root_el, self._cond_edit)
            if not edit_el:
                return ComposerSnapshot(available=True, chat_key=chat_key, editor_found=False)

            try:
                cls_b = ctypes.c_void_p()
                _vtable_call(edit_el, 30, ctypes.c_long, ctypes.POINTER(ctypes.c_void_p))(edit_el, ctypes.byref(cls_b))
                cls_str = _bstr_to_str(cls_b.value)

                focused = wintypes.BOOL()
                _vtable_call(edit_el, 26, ctypes.c_long, ctypes.POINTER(wintypes.BOOL))(edit_el, ctypes.byref(focused))
                is_focused = bool(focused.value)

                cls_lower = cls_str.lower()
                is_quill = "ql-editor" in cls_lower or "textarea" in cls_lower or not cls_lower
                editor_blank = "ql-blank" in cls_lower
                raw_val = self._get_value_pattern_text(edit_el)
            finally:
                _com_release(edit_el)

            if not is_quill:
                return ComposerSnapshot(available=True, chat_key=chat_key, editor_found=False)

            clean_val = "" if editor_blank else raw_val.strip()
            needle = (connector_name or "Gemini Bridge").strip().lstrip("@").lower()
            has_mention = bool(clean_val) and bool(needle) and (needle in clean_val.lower())

            # 仅在输入框为空且准备自动补挂时检查是否正在生成，降低 UIA 遍历开销
            is_generating = False
            if editor_blank and is_focused:
                for cond_stop in self._cond_stops:
                    stop_el = self._find_first(root_el, cond_stop)
                    if stop_el:
                        is_generating = True
                        _com_release(stop_el)
                        break

            return ComposerSnapshot(
                available=True,
                chat_key=chat_key,
                editor_found=True,
                editor_focused=is_focused,
                editor_blank=editor_blank,
                editor_text=clean_val,
                has_mention=has_mention,
                is_generating=is_generating,
            )
        except Exception:
            return ComposerSnapshot(available=False)
        finally:
            _com_release(root_el)

    def close_thread(self) -> None:
        for ptr in self._cond_stops:
            _com_release(ptr)
        self._cond_stops.clear()
        _com_release(self._cond_edit)
        self._cond_edit = 0
        _com_release(self._cond_doc)
        self._cond_doc = 0
        _com_release(self._uia)
        self._uia = 0
        if self._com_inited and _ole32 is not None:
            try:
                _ole32.CoUninitialize()
            except Exception:
                pass
            self._com_inited = False


def _find_mode_button(probe: WindowsUIAProbe, root_el: int, names: tuple[str, ...]) -> int:
    allowed_types = {UIA_BUTTON_CONTROL_TYPE, UIA_RADIO_CONTROL_TYPE, UIA_TABITEM_CONTROL_TYPE}
    for label in names:
        cond = probe._create_str_cond(UIA_NAME_PROP, label)
        if not cond:
            continue
        try:
            el = probe._find_first(root_el, cond)
            if not el:
                continue
            ctype = ctypes.c_int(0)
            hr = _vtable_call(el, 21, ctypes.c_long, ctypes.POINTER(ctypes.c_int))(el, ctypes.byref(ctype))
            if hr == 0 and ctype.value in allowed_types:
                return el
            _com_release(el)
        finally:
            _com_release(cond)
    return 0


def ensure_gemini_task_mode(hwnd: int) -> tuple[bool, str]:
    """仅在用户手动点击『子代理派单』按钮且当前停在空白新对话首页时，尝试切到 Task 模式。

    双重防误点：必须为新对话首页，且窗口内同时存在 Chat/对话 与 Task/任务 按钮；
    绝不后台静默调用，绝不自动按回车发送。
    """
    if not IS_WINDOWS or not target_is_foreground(hwnd):
        return False, "unsupported"
    probe = WindowsUIAProbe()
    if not probe.init_thread():
        return False, "uia_unavailable"
    root_ptr = ctypes.c_void_p()
    try:
        hr = _vtable_call(probe._uia, 6, ctypes.c_long, wintypes.HWND, ctypes.POINTER(ctypes.c_void_p))(
            probe._uia, wintypes.HWND(hwnd), ctypes.byref(root_ptr)
        )
        if hr != 0 or not root_ptr.value:
            return False, "no_root"
        root_el = int(root_ptr.value)
        try:
            doc_el = probe._find_first(root_el, probe._cond_doc)
            chat_key = ""
            if doc_el:
                try:
                    chat_key = normalize_chat_key(probe._get_value_pattern_text(doc_el))
                finally:
                    _com_release(doc_el)
            snap = probe.probe(hwnd, "")
            if not (is_new_chat_home_key(chat_key) and snap.chat_key == chat_key and snap.editor_blank
                    and snap.editor_found and not snap.is_generating):
                return False, "not_new_chat"

            task_el = _find_mode_button(probe, root_el, ("Task", "任务"))
            if not task_el:
                return False, "task_not_found"
            chat_el = _find_mode_button(probe, root_el, ("Chat", "对话"))
            if not chat_el:
                _com_release(task_el)
                return False, "chat_pair_missing"
            refs = [task_el, chat_el]
            try:
                patterns, containers = [], []
                for element in (task_el, chat_el):
                    pattern = ctypes.c_void_p()
                    if _vtable_call(element, 16, ctypes.c_long, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p))(
                        element, UIA_SELECTION_ITEM_PATTERN_ID, ctypes.byref(pattern)
                    ) != 0 or not pattern.value:
                        return False, "manual"
                    refs.append(pattern.value)
                    patterns.append(pattern.value)
                    container = ctypes.c_void_p()
                    if _vtable_call(pattern.value, 7, ctypes.c_long, ctypes.POINTER(ctypes.c_void_p))(
                        pattern.value, ctypes.byref(container)
                    ) != 0 or not container.value:
                        return False, "manual"
                    refs.append(container.value)
                    containers.append(container.value)
                same = wintypes.BOOL()
                if _vtable_call(probe._uia, 3, ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p,
                                ctypes.POINTER(wintypes.BOOL))(probe._uia, *containers, ctypes.byref(same)) != 0 or not same.value:
                    return False, "not_paired"

                def selected(ptr):
                    flag = wintypes.BOOL()
                    hr = _vtable_call(ptr, 6, ctypes.c_long, ctypes.POINTER(wintypes.BOOL))(ptr, ctypes.byref(flag))
                    return bool(flag.value) if hr == 0 else None

                active = selected(patterns[0])
                if active:
                    return True, "already_task"
                if active is None or not selected(patterns[1]) or not target_is_foreground(hwnd):
                    return False, "manual"
                if _vtable_call(patterns[0], 3, ctypes.c_long)(patterns[0]) == 0:
                    for _ in range(5):
                        time.sleep(0.06)
                        if not target_is_foreground(hwnd):
                            break
                        if selected(patterns[0]):
                            return True, "switched"
                return False, "unverified"
            finally:
                for ptr in reversed(refs):
                    _com_release(ptr)
        finally:
            _com_release(root_el)
    except Exception:
        return False, "error"
    finally:
        probe.close_thread()


class AutoMentionStateMachine:
    """自动续挂 @Gemini Bridge 的纯逻辑状态机（与 Win32 解耦，便于单测）。"""

    def __init__(self, store_path: Path | None = None) -> None:
        self.store_path = store_path
        self.activated_chats: list[str] = []
        self._activated_set: set[str] = set()
        self._suppressed_chats: set[str] = set()
        self._last_chat_key: str = ""
        self._last_was_mention_only: bool = False
        self._last_saw_activity: bool = False
        self._last_injected_at: float = 0.0
        self._last_injected_chat: str = ""
        self._load()

    def _load(self) -> None:
        if not self.store_path or not self.store_path.is_file():
            return
        try:
            data = json.loads(self.store_path.read_text(encoding="utf-8"))
            items = data.get("activatedChats") if isinstance(data, dict) else []
            if isinstance(items, list):
                cleaned: list[str] = []
                for x in items:
                    k = normalize_chat_key(str(x))
                    if is_persistent_chat_key(k) and k not in cleaned:
                        cleaned.append(k)
                self.activated_chats = cleaned[-MAX_ACTIVATED_CHATS:]
                self._activated_set = set(self.activated_chats)
        except Exception:
            pass

    def _save(self) -> None:
        if not self.store_path:
            return
        try:
            self.store_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.store_path.with_suffix(".json.tmp")
            tmp.write_text(
                json.dumps({"activatedChats": self.activated_chats[-MAX_ACTIVATED_CHATS:]}, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            tmp.replace(self.store_path)
        except Exception:
            pass

    @property
    def current_chat_key(self) -> str:
        return self._last_chat_key

    def is_chat_activated(self, chat_key: str = "") -> bool:
        k = normalize_chat_key(chat_key or self._last_chat_key)
        return bool(k) and k in self._activated_set

    def activate_chat(self, chat_key: str = "") -> str:
        k = normalize_chat_key(chat_key or self._last_chat_key)
        if not k:
            return ""
        self._suppressed_chats.discard(k)
        if k not in self._activated_set:
            self.activated_chats.append(k)
            if len(self.activated_chats) > MAX_ACTIVATED_CHATS:
                self.activated_chats = self.activated_chats[-MAX_ACTIVATED_CHATS:]
            self._activated_set = set(self.activated_chats)
            if is_persistent_chat_key(k):
                self._save()
        return k

    def deactivate_chat(self, chat_key: str = "") -> str:
        k = normalize_chat_key(chat_key or self._last_chat_key)
        if not k:
            return ""
        if k in self._activated_set:
            self.activated_chats = [x for x in self.activated_chats if x != k]
            self._activated_set.discard(k)
            self._save()
        self._suppressed_chats.add(k)
        return k

    def mark_manual_mention(self, chat_key: str = "", now: float | None = None) -> None:
        """用户主动点击「⚡ 贴 @」或热键后调用：激活该对话并重置防双插冷却。"""
        ts = time.monotonic() if now is None else now
        k = self.activate_chat(chat_key)
        self._last_injected_at = ts
        self._last_injected_chat = k
        self._last_was_mention_only = True
        self._last_saw_activity = False

    def evaluate(
        self,
        snap: ComposerSnapshot,
        *,
        enabled: bool,
        all_chats: bool,
        is_foreground: bool,
        has_active_calls: bool,
        has_pending_approvals: bool,
        connector_name: str,
        now: float | None = None,
    ) -> tuple[bool, str]:
        """根据最新采样决定本周期是否自动写入 @ 前缀。返回 (should_inject, reason)。"""
        ts = time.monotonic() if now is None else now
        if not snap.available:
            return False, "unavailable"

        chat_key = normalize_chat_key(snap.chat_key)
        if chat_key and chat_key != self._last_chat_key:
            # 切换到了另一个对话：重置单轮手动删除静默（若之前是在 /app 新对话刚激活并跳转到了 /app/<id>，平滑继承激活态）
            prev_key = self._last_chat_key
            if prev_key == "/app" and is_persistent_chat_key(chat_key) and prev_key in self._activated_set:
                self.activate_chat(chat_key)
            self._last_chat_key = chat_key
            self._suppressed_chats.discard(chat_key)
            self._last_was_mention_only = False
            self._last_saw_activity = False

        # 若本对话正在运行本地 Bridge 工具，自动视该对话为已激活，方便下一轮无缝续挂
        if has_active_calls and chat_key and is_persistent_chat_key(chat_key):
            self.activate_chat(chat_key)

        if snap.is_generating or has_active_calls:
            self._last_saw_activity = True
            if chat_key:
                self._suppressed_chats.discard(chat_key)
            return False, "busy"

        if not snap.editor_found:
            return False, "no_editor"

        # 追踪用户是否刚把仅有 @ 前缀的框手动退格删空
        needle = (connector_name or "Gemini Bridge").strip().lstrip("@").lower()
        if not snap.editor_blank:
            txt_l = snap.editor_text.strip().lower()
            is_mention_only = snap.has_mention and (
                txt_l in (needle, f"@{needle}") or len(txt_l) <= len(needle) + 3
            )
            self._last_was_mention_only = is_mention_only
            if not is_mention_only and txt_l:
                # 用户已经输入了实质正文，后续若变空属于发完消息而非删空前缀
                self._last_saw_activity = True
            return False, "not_blank"

        # 到这里：输入框已为空 (editor_blank == True)
        if self._last_was_mention_only and not self._last_saw_activity:
            # 刚才是纯 @ 前缀，没有任何生成/工具活动，突然变空 => 用户主动按退格删掉了！
            if chat_key:
                self._suppressed_chats.add(chat_key)
            self._last_was_mention_only = False
            return False, "user_cleared"

        if not enabled or not is_foreground or has_pending_approvals:
            return False, "gated"

        if not snap.editor_focused or snap.has_mention:
            return False, "not_ready"

        if chat_key and chat_key in self._suppressed_chats:
            return False, "suppressed"

        chat_eligible = all_chats or (bool(chat_key) and chat_key in self._activated_set)
        if not chat_eligible:
            return False, "not_activated"

        if (ts - self._last_injected_at) < AUTO_INJECT_COOLDOWN_SEC:
            return False, "cooldown"

        # 准许自动写入！
        self._last_injected_at = ts
        self._last_injected_chat = chat_key
        self._last_was_mention_only = True
        self._last_saw_activity = False
        return True, "auto_inject"


class AutoMentionWatcher:
    """后台非阻塞守望线程，低频探测 Gemini.exe 输入框并按状态机自动无剪贴板补挂 @。"""

    def __init__(
        self,
        *,
        store_path: Path,
        get_context: Callable[[], dict],
        on_state_change: Callable[[], None] | None = None,
        on_injected: Callable[[str], None] | None = None,
    ) -> None:
        self.state = AutoMentionStateMachine(store_path=store_path)
        self._get_context = get_context
        self._on_state_change = on_state_change
        self._on_injected = on_injected
        self._lock = threading.Lock()
        self._stop_ev = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_ui_sig: tuple[str, bool] = ("", False)

    def start(self) -> None:
        if not IS_WINDOWS or self._thread is not None:
            return
        self._stop_ev.clear()
        self._thread = threading.Thread(target=self._run, name="AutoMentionWatcher", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_ev.set()
        if self._thread is not None:
            self._thread.join(timeout=1.2)
            self._thread = None

    def mark_manual_mention(self) -> None:
        changed = False
        with self._lock:
            self.state.mark_manual_mention()
            changed = self._check_changed_locked()
        if changed:
            self._fire_state_change()

    def toggle_current_chat(self) -> tuple[bool, str]:
        """切换当前对话的自动续挂状态，返回 (now_activated, chat_key)。"""
        changed = False
        result: tuple[bool, str] = (False, "")
        with self._lock:
            k = self.state.current_chat_key
            if not k:
                return False, ""
            if self.state.is_chat_activated(k):
                self.state.deactivate_chat(k)
                changed = self._check_changed_locked()
                result = (False, k)
            else:
                self.state.activate_chat(k)
                changed = self._check_changed_locked()
                result = (True, k)
        if changed:
            self._fire_state_change()
        return result

    def is_current_chat_activated(self) -> bool:
        with self._lock:
            return self.state.is_chat_activated()

    def get_current_chat_key(self) -> str:
        with self._lock:
            return self.state.current_chat_key

    def _check_changed_locked(self) -> bool:
        sig = (self.state.current_chat_key, self.state.is_chat_activated())
        if sig != self._last_ui_sig:
            self._last_ui_sig = sig
            return True
        return False

    def _fire_state_change(self) -> None:
        if self._on_state_change:
            try:
                self._on_state_change()
            except Exception:
                pass

    def _run(self) -> None:
        probe = WindowsUIAProbe()
        try:
            while not self._stop_ev.is_set():
                try:
                    ctx = self._get_context()
                except Exception:
                    self._stop_ev.wait(0.8)
                    continue

                hwnd = int(ctx.get("hwnd") or 0)
                is_fg = bool(ctx.get("is_foreground"))
                enabled = bool(ctx.get("enabled"))
                all_chats = bool(ctx.get("all_chats"))
                has_active = bool(ctx.get("has_active_calls"))
                has_approvals = bool(ctx.get("has_pending_approvals"))
                connector_name = str(ctx.get("connector_name") or "Gemini Bridge")
                mention_text = str(ctx.get("mention_text") or "@Gemini Bridge ")

                if not hwnd or not is_fg:
                    self._stop_ev.wait(0.55)
                    continue

                snap = probe.probe(hwnd, connector_name)
                changed = False
                with self._lock:
                    should_inject, _reason = self.state.evaluate(
                        snap,
                        enabled=enabled,
                        all_chats=all_chats,
                        is_foreground=is_fg,
                        has_active_calls=has_active,
                        has_pending_approvals=has_approvals,
                        connector_name=connector_name,
                    )
                    changed = self._check_changed_locked()
                if changed:
                    self._fire_state_change()

                if should_inject and INPUT_LOCK.acquire(blocking=False):
                    try:
                        if _wait_modifiers_released(0.2) is False:
                            continue
                        # 二次复核当前仍处于前台空框，避免极短切换间隙误输入
                        recheck = probe.probe(hwnd, connector_name)
                        if (
                            recheck.available
                            and recheck.editor_found
                            and recheck.editor_focused
                            and recheck.editor_blank
                            and not recheck.has_mention
                            and not recheck.is_generating
                            and recheck.chat_key == snap.chat_key
                            and not self._stop_ev.is_set()
                            and target_is_foreground(hwnd)
                        ):
                            if _send_unicode_text(mention_text):
                                if self._on_injected:
                                    try:
                                        self._on_injected(connector_name)
                                    except Exception:
                                        pass
                    finally:
                        INPUT_LOCK.release()
                    self._stop_ev.wait(0.9)
                else:
                    self._stop_ev.wait(0.45 if enabled else 0.9)
        finally:
            probe.close_thread()
