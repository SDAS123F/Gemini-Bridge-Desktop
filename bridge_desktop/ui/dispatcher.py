"""Bounded, main-thread-only consumption of background results."""
from functools import wraps
import logging
import queue
import threading
import time


class Dispatcher:
    def __init__(self):
        self.require_main()
        self.queue = queue.SimpleQueue()

    @staticmethod
    def require_main():
        if threading.current_thread() is not threading.main_thread():
            raise RuntimeError("UI operations must run on the main thread")

    def post(self, callback):
        self.queue.put_nowait(callback)

    def drain(self, closing):
        self.require_main()
        deadline = time.monotonic() + .008
        for _ in range(64):
            if closing() or time.monotonic() >= deadline:
                break
            try:
                callback = self.queue.get_nowait()
            except queue.Empty:
                break
            try:
                callback()
            except Exception:
                logging.getLogger(__name__).exception("UI callback failed")

    def later(self, root, delay_ms, callback):
        self.require_main()
        return root.after(delay_ms, callback)


def ui_only(method):
    """Require every drawer entry point to pass the main thread guard."""
    @wraps(method)
    def checked(self, *args, **kwargs):
        self._dispatcher.require_main()
        return method(self, *args, **kwargs)
    return checked
