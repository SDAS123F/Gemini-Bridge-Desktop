"""One immutable query per panel. All windows share the island poller."""
from __future__ import annotations

from dataclasses import dataclass, replace
import tkinter as tk
from tkinter import ttk

from .dispatcher import ui_only
from ..win32_dock import apply_floating_window_style


GROUPS = {"全部": "", "对话": "sessionPath", "来源": "connectionId", "工作区": "projectId"}
SEARCH = ("action", "summary", "projectId", "sessionPath", "connectionId", "source", "log")


@dataclass(frozen=True)
class RecordFilter:
    field: str = ""
    value: str = ""
    keyword: str = ""

    def matches(self, row):
        if self.field and (not self.value or row.get(self.field) != self.value):
            return False
        word = self.keyword.strip().lower()
        return not word or any(word in str(row.get(k) or "").lower() for k in SEARCH)

    def params(self):
        result = {self.field: self.value} if self.field else {}
        if self.keyword.strip():
            result["keyword"] = self.keyword.strip()
        return result


def choices(field, dash, rows, current):
    values = {}
    if field == "sessionPath":
        paths = [r.get("sessionPath") for r in rows]
        paths.extend(s.get("path") for s in dash.get("chatSessions", []))
        for path in paths:
            if path and not path.startswith("draft:"):
                values[path] = path
        matches = [p for p in values if p.lower() == current.lower()]
        if current in values or len(matches) == 1:
            active = current if current in values else matches[0]
            return {active: "● 当前  " + active, **{k:v for k,v in values.items() if k != active}}
        if current and not matches and current.startswith("/") and current not in ("/", "/app"):
            return {current: "● 当前  " + current, **values}
    elif field in ("connectionId", "projectId"):
        source = field == "connectionId"
        for item in dash.get("connections" if source else "projects", []):
            if item.get("id"):
                values[item["id"]] = item.get("label") or item["id"]
        for row in rows:
            if row.get(field):
                values[row[field]] = (row.get("source") if source else "") or row[field]
        return {key: label + " · " + key if key != label else key for key, label in values.items()}
    return values


class RecordPanel:
    """Stable controls and keyed Treeview items. No timers or global bindings."""
    def __init__(self, app, parent, rule, *, detached=False):
        self._dispatcher = app._dispatcher
        self._dispatcher.require_main()
        self.app, self.rule = app, rule
        self.detached = detached
        self.keys = []
        self.running = {}
        self.rows = {}
        self.frame = ttk.Frame(parent, padding=6)
        self.frame.pack(fill="both", expand=True)
        controls = ttk.Frame(self.frame)
        controls.pack(fill="x")
        self.mode = ttk.Combobox(controls, state="readonly", values=tuple(GROUPS), width=7)
        self.mode.current(list(GROUPS.values()).index(rule.field))
        self.mode.pack(side="left")
        self.mode.bind("<<ComboboxSelected>>", self.change_mode)
        self.choice = ttk.Combobox(controls, state="readonly", width=21)
        self.choice.pack(side="left", fill="x", expand=True, padx=4)
        self.choice.bind("<<ComboboxSelected>>", self.select)
        if not detached:
            ttk.Button(controls, text="🗖 拆出独立窗口", command=lambda: app.open_records_window(self.rule)).pack(side="right")
        else:
            self.pinned = tk.BooleanVar(master=self.frame, value=False)
            ttk.Checkbutton(controls, text="始终置顶", variable=self.pinned,
                            command=self.toggle_pin).pack(side="right")
        search = ttk.Frame(self.frame)
        search.pack(fill="x", pady=5)
        ttk.Label(search, text="路径 / 关键词  ").pack(side="left")
        self.entry = ttk.Entry(search, width=16)
        self.entry.insert(0, rule.keyword)
        self.entry.pack(side="left", expand=True, fill="x")
        self.entry.bind("<KeyRelease>", self.search)
        self.entry.bind("<<Paste>>", self.paste)
        ttk.Button(search, text="清空", width=6, command=self.clear).pack(side="left")
        ttk.Button(search, text="刷新", width=6, command=app.refresh_records).pack(side="left", padx=(4,0))
        self.total = ttk.Label(self.frame)
        self.total.pack(fill="x")
        box = ttk.Frame(self.frame)
        box.pack(fill="both", expand=True, pady=5)
        self.tree = ttk.Treeview(box, columns=("status","tool","detail"), show="headings",
                                 selectmode="browse", height=16 if detached else 8)
        for col, label, width in (("status","状态",65), ("tool","工具",115), ("detail","操作 / 来源 / 工作区",176)):
            self.tree.heading(col, text=label)
            self.tree.column(col, width=width, minwidth=45, stretch=col=="detail")
        self.tree.tag_configure("live", foreground="#1667bf")
        scroll = ttk.Scrollbar(box, command=self.tree.yview)
        scroll.pack(side="right", fill="y")
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.pack(side="left", fill="both", expand=True)
        self.tree.bind("<<TreeviewSelect>>", self.selection)
        self.detail = ttk.Label(self.frame, wraplength=390, justify="left")
        self.detail.pack(fill="x")
        self.stop_btn = ttk.Button(self.frame, text="中止选中的任务", state="disabled", command=self.stop)
        self.stop_btn.pack(side="right")
        if not detached:
            ttk.Button(self.frame, text="重连隧道", command=app._refresh_tunnel).pack(side="left")
        self.refresh()

    @ui_only
    def toggle_pin(self):
        self.frame.winfo_toplevel().attributes("-topmost", self.pinned.get())

    @ui_only
    def change_mode(self, _event=None):
        self.rule = replace(self.rule, field=GROUPS[self.mode.get()], value="")
        self.refresh()

    @ui_only
    def select(self, _event=None):
        index = self.choice.current()
        if 0 <= index < len(self.keys):
            self.rule = replace(self.rule, value=self.keys[index])
            self.refresh()

    @ui_only
    def search(self, _event=None):
        raw = self.entry.get()
        word = "".join(c for c in raw if ord(c) >= 32)[:256]
        if raw != word:
            self.entry.delete(0, "end")
            self.entry.insert(0, word)
        if word != self.rule.keyword:
            self.rule = replace(self.rule, keyword=word)
            self.refresh()

    @ui_only
    def paste(self, _event=None):
        try:
            text = self.entry.clipboard_get()
        except tk.TclError:
            return "break"
        if self.entry.selection_present():
            self.entry.delete("sel.first", "sel.last")
        self.entry.insert("insert", text.strip()[:256])
        self.search()
        return "break"

    @ui_only
    def clear(self):
        self.entry.delete(0, "end")
        self.search()

    @ui_only
    def selection(self, _event=None):
        chosen = next(iter(self.tree.selection()), "")
        self.stop_btn.configure(state="normal" if chosen in self.running else "disabled")
        self.detail.configure(text=self.rows.get(chosen, ("","",""))[2][:180])

    @ui_only
    def stop(self):
        key = next(iter(self.tree.selection()), "")
        call = self.running.get(key)
        if not self.app.last_error and call and any(r.get("id") == call and r.get("stoppable") and self.rule.matches(r)
                        for r in (self.app.dashboard or {}).get("activeCalls", [])):
            self.app._stop_call(call)

    @ui_only
    def refresh(self):
        app = self.app
        dashboard = app.dashboard or {}
        live = dashboard.get("activeCalls") or []
        current = ""
        if self.rule.field == "sessionPath" and app._auto_mention:
            current = app._auto_mention.get_current_chat_key() or ""
        options = choices(self.rule.field, dashboard, [*live, *app.activities], current)
        if self.rule.field and self.rule.value:
            options.setdefault(self.rule.value, self.rule.value)
        if not self.rule.value and options:
            self.rule = replace(self.rule, value=next(iter(options)))
        if not self.detached:
            app._records_rule = self.rule
        labels = tuple(options.values())
        if labels != getattr(self, "_labels", None):
            self._labels = labels
            self.keys = list(options)
            self.choice.configure(values=labels, state="readonly" if labels else "disabled")
        label = options.get(self.rule.value, "无会话编号" if self.rule.field == "sessionPath" else "全部")
        if self.choice.get() != label:
            self.choice.set(label)
        if self.detached:
            title = "本机工具记录 · " + " · ".join(filter(None, (label, self.rule.keyword)))
            if title != getattr(self, "_title", None):
                self.frame.winfo_toplevel().title(title)
                self._title = title
        result = app._record_pages.get(self.rule, {})
        history = [r for r in result.get("items", app.activities) if self.rule.matches(r)]
        active = [r for r in live if self.rule.matches(r)]
        totals = result.get("recordTotals") or {}
        tokens = totals.get("tokens", sum(int(r.get("estTokens") or 0) for r in history))
        prefix = "分组" if totals else "近期"
        if app.last_error or result.get("error"):
            prefix = "读取失败 · 缓存"
        text = f"{prefix} {totals.get('count', len(history))} 条 · 估算 {tokens:,} Token · 执行中 {len(active)}"
        if text != getattr(self, "_summary", None):
            self.total.configure(text=text)
            self._summary = text
        rows, running = {}, {}
        for is_active, data in ((True, active), (False, history)):
            for row in data:
                key = ("live/" if is_active else "log/") + str(row.get("id"))
                detail = " · ".join(str(row[k]) for k in ("summary","source","projectId","sessionPath","createdAt") if row.get(k))
                rows[key] = ("执行中" if is_active else row.get("status", ""), row.get("action", ""), detail.replace("\n", " ")[:500])
                if is_active and not app.last_error and row.get("stoppable"):
                    running[key] = row["id"]
        if rows == self.rows and running == self.running and list(rows) == list(self.rows):
            return
        for key in self.rows.keys() - rows.keys():
            self.tree.delete(key)
        for index, (key, values) in enumerate(rows.items()):
            if key not in self.rows:
                self.tree.insert("", index, iid=key, values=values, tags=("live",) if key.startswith("live/") else ())
            else:
                if self.rows[key] != values:
                    self.tree.item(key, values=values)
                if self.tree.index(key) != index:
                    self.tree.move(key, "", index)
        self.rows, self.running = rows, running
        self.selection()


class RecordsWindow:
    def __init__(self, app, rule):
        self._dispatcher = app._dispatcher
        self._dispatcher.require_main()
        self.app = app
        self.win = tk.Toplevel(app.root)
        self.win.withdraw()
        try:
            self.win.minsize(455, 260)
            self.win.geometry("700x440")
            self.panel = RecordPanel(app, self.win, rule, detached=True)
            self.win.protocol("WM_DELETE_WINDOW", self.close)
            self.win.bind("<Destroy>", self._destroyed)
            self.win.update_idletasks()
            hwnd = int(self.win.winfo_id())
            apply_floating_window_style(hwnd, no_activate=True, always_on_top=False)
            self.win.deiconify()
            self.win.update_idletasks()
            apply_floating_window_style(hwnd, no_activate=False, always_on_top=False)
        except Exception:
            self.win.destroy()
            raise

    @ui_only
    def _destroyed(self, event):
        if event.widget is self.win:
            self.app._record_windows.discard(self)
            self.app._prune_record_pages()

    @ui_only
    def close(self):
        if self in self.app._record_windows:
            self.win.destroy()
