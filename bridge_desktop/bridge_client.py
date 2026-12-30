"""双通道本机 Gemini Bridge 通信客户端。

优先同进程直调已安装的 `gemini_bridge.native_host.dispatch`（零进程开销、毫秒响应）；
若在独立 Python 环境中运行，则自动回退到 `%LOCALAPPDATA%\\GeminiBridge\\native-host.cmd`
持久 4 字节前缀 Native Messaging stdio 管道，与网页端共用同一套本地协议与状态目录。
"""

from __future__ import annotations

import json
import os
import struct
import subprocess
import threading
from pathlib import Path
from typing import Any

from .config import bridge_state_dir


class BridgeClientError(RuntimeError):
    """本机 Bridge 控制通信异常。"""


class BridgeClient:
    """线程安全的本机 Gemini Bridge 控制面客户端。"""

    def __init__(self, state_dir: Path | str | None = None, *, prefer_inproc: bool = True) -> None:
        self.state_dir = Path(state_dir) if state_dir else bridge_state_dir()
        self._lock = threading.Lock()
        self._closed = threading.Event()
        self.pipe_timeout = 10.0
        self._dispatch_fn = None
        self._proc: subprocess.Popen[bytes] | None = None
        if prefer_inproc:
            self._dispatch_fn = self._try_load_inproc_dispatch()

    @staticmethod
    def _try_load_inproc_dispatch():
        try:
            from gemini_bridge.native_host import dispatch as native_dispatch

            return native_dispatch
        except Exception:
            return None

    @property
    def transport_mode(self) -> str:
        return "inproc" if self._dispatch_fn is not None else "native_stdio"

    def close(self) -> None:
        self._closed.set()
        self._close_proc_locked()

    def _close_proc_locked(self) -> None:
        proc, self._proc = self._proc, None
        if proc is None:
            return

        def reap():
            try:
                proc.terminate()
                proc.wait(timeout=1.5)
            except Exception:
                try:
                    proc.kill()
                    proc.wait(timeout=1)
                except Exception:
                    pass
            for stream in (proc.stdin, proc.stdout):
                if stream:
                    try:
                        stream.close()
                    except Exception:
                        pass
        threading.Thread(target=reap, daemon=True).start()


    def _ensure_proc_locked(self) -> subprocess.Popen[bytes]:
        if self._closed.is_set():
            raise BridgeClientError("Client closed")
        if self._proc is not None and self._proc.poll() is None:
            return self._proc
        self._close_proc_locked()
        host_cmd = self.state_dir / "native-host.cmd"
        if not host_cmd.is_file():
            raise BridgeClientError(f"未找到本机 Native Host 入口：{host_cmd}")
        env = dict(os.environ)
        env["GEMINI_BRIDGE_STATE_DIR"] = str(self.state_dir)
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        self._proc = subprocess.Popen(
            [str(host_cmd)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=env,
            creationflags=creationflags,
        )
        if self._closed.is_set():
            self._close_proc_locked()
            raise BridgeClientError("Client closed")
        return self._proc

    @staticmethod
    def _exchange(proc, frame):
        assert proc.stdin is not None and proc.stdout is not None
        proc.stdin.write(frame)
        proc.stdin.flush()
        header = proc.stdout.read(4)
        if len(header) != 4:
            raise EOFError("native host closed stdout")
        length = struct.unpack("<I", header)[0]
        if length <= 0 or length > 8 * 1024 * 1024:
            raise ValueError(f"invalid native response length: {length}")
        body = proc.stdout.read(length)
        if len(body) != length:
            raise EOFError("truncated native host body")
        parsed = json.loads(body.decode("utf-8"))
        if not isinstance(parsed, dict):
            raise ValueError("native host returned non-object")
        return parsed

    def _call_stdio_locked(self, payload: dict[str, Any]) -> dict[str, Any]:
        import concurrent.futures
        readonly = payload["op"] in {"dashboard.get", "approvals.list", "activity.list", "memory.list",
                                     "memory.checkpoint_read", "subagent.list", "subagent.settings_get"}
        encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        frame = struct.pack("<I", len(encoded)) + encoded
        for attempt in range(2 if readonly else 1):
            proc = self._ensure_proc_locked()
            try:
                future = concurrent.futures.Future()
                def exchange(proc=proc, future=future):
                    try:
                        future.set_result(self._exchange(proc, frame))
                    except Exception as exc:
                        future.set_exception(exc)
                threading.Thread(target=exchange, daemon=True).start()
                return future.result(timeout=120 if payload["op"] == "memory.pick_dir" else self.pipe_timeout)
            except Exception as exc:
                self._close_proc_locked()
                if not readonly or attempt == 1 or self._closed.is_set():
                    raise BridgeClientError(f"本机 Bridge 管道通信失败：{exc}") from exc
        raise BridgeClientError("本机 Bridge 管道通信失败。")

    def request(self, op: str, **fields: Any) -> dict[str, Any]:
        """向本机 Gemini Bridge 发送一条 v1 控制协议请求并返回 data。"""
        payload: dict[str, Any] = {"v": 1, "op": op}
        payload.update(fields)
        with self._lock:
            if self._dispatch_fn is not None:
                resp = self._dispatch_fn(payload, directory=self.state_dir)
            else:
                resp = self._call_stdio_locked(payload)
        if not isinstance(resp, dict):
            raise BridgeClientError("本机 Bridge 返回了无效响应。")
        if resp.get("ok") is not True:
            err = resp.get("error") or {}
            msg = err.get("message") if isinstance(err, dict) else str(err)
            raise BridgeClientError(msg or f"操作 {op} 失败。")
        data = resp.get("data")
        return data if isinstance(data, dict) else {"value": data}

    # --- 语义化便捷接口 ---

    def get_dashboard(self) -> dict[str, Any]:
        return self.request("dashboard.get")

    def list_approvals(self) -> list[dict[str, Any]]:
        data = self.request("approvals.list")
        items = data.get("items")
        return items if isinstance(items, list) else []

    def decide_approval(self, approval_id: str, decision: str) -> dict[str, Any]:
        return self.request("approvals.decide", id=approval_id, decision=decision)

    def list_activity(self, cursor: int | None = None) -> list[dict[str, Any]]:
        data = self.request("activity.list", cursor=None if cursor is None else str(cursor))
        items = data.get("items")
        return items if isinstance(items, list) else []

    def save_policy(self, project_id: str, policy: dict[str, Any], revision: int) -> dict[str, Any]:
        return self.request("policy.save", projectId=project_id, policy=policy, revision=revision)

    def stop_call(self, call_id: str) -> dict[str, Any]:
        return self.request("calls.stop", id=call_id)

    def set_preferences(self, **prefs: Any) -> dict[str, Any]:
        clean = {
            k: v
            for k, v in prefs.items()
            if k in ("disableSessionTickets", "autoMemoryAnchor", "customMemoryDir")
        }
        return self.request("settings.set", **clean)

    def open_memory_dir(self, kind: str = "memory") -> dict[str, Any]:
        return self.request("memory.open_dir", kind=kind)

    def pick_memory_dir(self, initial_path: str | None = None) -> dict[str, Any]:
        if initial_path:
            return self.request("memory.pick_dir", initialPath=initial_path)
        return self.request("memory.pick_dir")

    def refresh_tunnel(self) -> dict[str, Any]:
        return self.request("tunnel.refresh")

    def add_workspace(self, path: str, *, name: str | None = None, make_default: bool = True) -> dict[str, Any]:
        extra: dict[str, Any] = {"path": path, "makeDefault": make_default}
        if name:
            extra["name"] = name
        return self.request("projects.add", **extra)

    def remove_workspace(self, project_id: str) -> dict[str, Any]:
        return self.request("projects.remove", projectId=project_id)

    def set_default_workspace(self, project_id: str, *, fallback_path: str = "") -> dict[str, Any]:
        """切换后端默认优先工作区；若后端较旧不支持 projects.set_default，自动降级走 projects.add(makeDefault=True)。"""
        try:
            return self.request("projects.set_default", projectId=project_id)
        except BridgeClientError as exc:
            if exc.code == "unsupported" and fallback_path:
                return self.add_workspace(fallback_path, name=project_id, make_default=True)
            raise
