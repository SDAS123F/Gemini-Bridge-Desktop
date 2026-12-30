from __future__ import annotations

import json
import threading
import time
from typing import Any
from ..browser_helper import get_cursor_trace_enabled
from ..subagent_helper import get_subagent_settings, list_subagent_tasks
from ..visual_helper import list_visual_items, visual_queue_revision
from ..sound import play_chime_async
from .presentation import format_approval_risk
from .policy import resolve_project_policy_targets
from .dispatcher import ui_only


class PollingView:
    @ui_only
    def _poll_visual(self, *, force=False):
        if self._closing or self._visual_inflight or self._visual_busy:
            return
        self._visual_inflight = True
        self._visual_generation += 1
        generation = self._visual_generation
        state_dir = self.client.state_dir
        previous = self._visual_rev
        due = force or bool(self._visual_error) or time.monotonic() - self._visual_checked >= 20

        def worker():
            error = ""
            snapshot = None
            try:
                rev = visual_queue_revision(state_dir)
                if due or previous != rev:
                    data = list_visual_items(state_dir, limit=16)
                    # The immutable snapshot must refer to the revision actually read.
                    if rev == visual_queue_revision(state_dir):
                        snapshot = (rev, json.dumps(data), time.monotonic())
            except Exception:
                error = "视觉队列暂不可用，保留最近一次记录"
            self._schedule(lambda: self._receive_visual(generation, snapshot, error))

        threading.Thread(target=worker, daemon=True, name="visual-poll").start()

    @ui_only
    def _receive_visual(self, generation, snapshot, error):
        if generation != self._visual_generation or self._closing:
            return
        self._visual_inflight = False
        if snapshot is None and not error:
            return
        self._visual_error = error
        if snapshot:
            rev, payload, checked = snapshot
            data = json.loads(payload)
            self._visual_items = data["items"]
            self._visual_pending = data["pendingCount"]
            self._visual_rev, self._visual_checked = rev, checked
        self._update_bar_visuals()
        if self.active_drawer == "visuals":
            self._render_popup(force=False)

    @ui_only
    def _trigger_poll_now(self, *, force_records=False) -> None:
        self._poll_visual()
        if self._poll_inflight or self._closing:
            return
        self._poll_inflight = True
        previous = self.dashboard or {}
        drawer = self.active_drawer
        previous_approvals = list(self.approvals)
        state_dir = self.client.state_dir
        loaded_revision = getattr(self, "_loaded_revision", None)
        activity_seq = getattr(self, "_loaded_activity_seq", None)

        queries = self._record_queries()
        missing = {rule for rule in queries if not self._record_pages.get(rule) or self._record_pages[rule].get("error")}

        def _worker() -> None:
            pages = {}
            dash = None
            approvals: list[dict[str, Any]] = []
            auto_approved: list[dict[str, Any]] = []
            activities = None
            err = ""
            shared = None
            try:
                dash = self.client.get_dashboard()
                svc_state = (dash.get("service") or {}).get("state")
                if svc_state == "ready":
                    # Retain the last pending cards if the native pipe drops during refresh.
                    approvals = previous_approvals
                    if dash.get("pendingCount", 1) or previous_approvals:
                        approvals = self.client.list_approvals()
                    changed = (force_records or activity_seq is None or dash.get("activitySeq") != activity_seq
                               or dash.get("chatSessions") != previous.get("chatSessions")
                               or dash.get("connections") != previous.get("connections"))
                    if (queries or drawer in ("records", "context", None)) and changed:
                        activities = self.client.list_activity()
                    for rule in (queries if changed else missing):
                        try:
                            pages[rule] = self.client.request("activity.list", cursor=None, recordTotals=True, **rule.params())
                        except Exception:
                            pages[rule] = {"error": True}
                revision = dash.get("stateRevision")
                if not revision or revision != loaded_revision:
                    shared = (list_subagent_tasks(state_dir, limit=20), get_subagent_settings(state_dir),
                              get_cursor_trace_enabled(state_dir))
            except Exception as exc:
                err = str(exc)
                if dash is None:
                    dash = previous
                    approvals = previous_approvals

            def _apply() -> None:
                self._poll_inflight = False
                if err or (dash.get("service") or {}).get("state") != "ready":
                    self._loaded_activity_seq = None
                elif activities is not None:
                    self._loaded_activity_seq = dash.get("activitySeq")
                if shared:
                    data, self._sa_settings, self._cursor_enabled = shared
                    self._sa_tasks, self._sa_counts = data["tasks"], data["counts"]
                    self._loaded_revision = revision
                self._apply_poll_result(dash, approvals, activities, err, auto_approved=auto_approved)
                self._push_records(pages)
                if self._records_pending:
                    self._records_pending = False
                    self.refresh_records()

            self._schedule(_apply)

        threading.Thread(target=_worker, name="bridge-desktop-poll", daemon=True).start()

    @ui_only
    def _apply_poll_result(
        self,
        dash: dict[str, Any] | None,
        approvals: list[dict[str, Any]],
        activities: list[dict[str, Any]] | None,
        err: str,
        *,
        auto_approved: list[dict[str, Any]] | None = None,
    ) -> None:
        previous = self.dashboard or {}
        self.dashboard = dash
        self.last_error = err
        pending = [a for a in approvals if a.get("status", "pending") == "pending"]
        self.approvals = pending
        if activities is not None:
            self.activities = activities[:20]

        if auto_approved:
            self._auto_approved_count += len(auto_approved)
            if self._visible and self.active_drawer is None:
                last_item = auto_approved[-1]
                label = str(last_item.get("summary") or last_item.get("action") or "本机操作").replace("\n", " ")
                self._toast_text = f"⚡ 已自动放行：{label[:26]}"
                self._toast_tone = "ok"
                self._toast_until = time.time() + 1.8

        # 维护当前选中项目（若后端默认工作区变化，或当前项不存在，跟随最新默认项目）
        projects = (dash or {}).get("projects") or []
        old_default = next((pr["id"] for pr in previous.get("projects", []) if pr.get("isDefault")), None)
        new_default = next((pr["id"] for pr in projects if pr.get("isDefault")), None)
        if not projects:
            self.selected_project_id = ""
        elif new_default != old_default or not any(pr.get("id") == self.selected_project_id for pr in projects):
            default_proj = next((pr for pr in projects if pr.get("isDefault")), projects[0])
            self.selected_project_id = str(default_proj.get("id") or "")

        # Explicit policy saves are authoritative. Never expand access from a timer.
        if dash and not self._policy_busy and self.cfg.get("autoApproveAll"):
            leases = self.cfg.get("autoPolicyLease", [])
            current = {(p["projectId"], p["policy"]["connectionId"]): p["revision"]
                       for p in resolve_project_policy_targets(dash)}
            if any(current.get((p["projectId"], p["policy"]["connectionId"])) != p["revision"]
                   for p in leases):
                self._set_auto_approve_mode(False)


        # 新到达待确认审批 -> 响提示音 + 自动亮起
        new_ids = [str(a.get("id") or "") for a in pending if str(a.get("id") or "") not in self._seen_approval_ids]
        for aid in new_ids:
            if aid:
                self._seen_approval_ids.add(aid)
        if new_ids and self.cfg.get("soundEnabled", True):
            _, risk_tone = format_approval_risk(pending[0])
            play_chime_async("high" if risk_tone == "danger" else "normal", int(self.cfg.get("soundVolume", 80)))

        # 清理已过期审批 ID 集合，防止长期运行膨胀
        active_id_set = {str(a.get("id") or "") for a in pending}
        if len(self._seen_approval_ids) > 128:
            self._seen_approval_ids = active_id_set

        # 后台长任务完成提醒：activeCalls 从运行中变为空闲（持续 >= 2s 且当前无待审批）
        cur_calls = (dash or {}).get("activeCalls") or []
        cur_call_ids = {str(c.get("id") or c.get("action") or "") for c in cur_calls if isinstance(c, dict)}
        now_ts = time.time()
        if cur_call_ids:
            if not self._active_call_ids:
                self._active_call_since = now_ts
            self._active_call_ids = cur_call_ids
        elif self._active_call_ids:
            elapsed = now_ts - self._active_call_since
            self._active_call_ids = set()
            self._active_call_since = 0.0
            if elapsed >= 2.0 and not pending and self.cfg.get("taskDoneSound", True):
                play_chime_async("done", int(self.cfg.get("soundVolume", 80)))
                if self._visible and self.active_drawer is None and not self._toast_text:
                    self._toast_text = "✅ 本机工具任务已完成"
                    self._toast_tone = "ok"
                    self._toast_until = now_ts + 2.4

        self._update_bar_visuals()
        self._render_popup(force=False)
