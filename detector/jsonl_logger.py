import json
import os
import threading
from datetime import datetime

from .config import Config


class JsonlLogger:
    def __init__(self, log_path=None):
        self.log_path = log_path or Config.LOG_PATH
        Config.ensure_dirs()
        self._lock = threading.Lock()
        self._file = None
        self._open()

    def _open(self):
        try:
            self._file = open(self.log_path, "a", encoding="utf-8", buffering=1)
        except Exception:
            self._file = None

    def _reopen_if_needed(self):
        if self._file is None or self._file.closed:
            self._open()

    def log(self, event_type, **fields):
        record = {
            "timestamp": datetime.now().isoformat(timespec="seconds"),
            "event": event_type,
        }
        record.update(fields)
        line = json.dumps(record, ensure_ascii=False, separators=(",", ":"))
        with self._lock:
            self._reopen_if_needed()
            if self._file is not None:
                try:
                    self._file.write(line + "\n")
                    self._file.flush()
                except Exception:
                    pass

    def close(self):
        with self._lock:
            if self._file:
                try:
                    self._file.close()
                except Exception:
                    pass
                self._file = None
