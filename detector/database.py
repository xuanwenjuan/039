import sqlite3
import os
import json
import threading
import queue
import time
import atexit
from datetime import datetime
from .config import Config


class AlertDatabase:
    _writer_thread = None
    _write_queue = None
    _write_thread_started = False
    _instance_refs = []

    @classmethod
    def _ensure_writer_thread(cls):
        if cls._writer_thread is not None and cls._writer_thread.is_alive():
            return
        cls._write_queue = queue.Queue(maxsize=5000)
        cls._writer_thread = threading.Thread(target=cls._writer_loop, daemon=True)
        cls._writer_thread.start()
        cls._write_thread_started = True
        atexit.register(cls._stop_writer_thread)

    @classmethod
    def _stop_writer_thread(cls):
        if cls._write_queue is not None:
            try:
                cls._write_queue.put(("__STOP__", None, None))
            except Exception:
                pass
        if cls._writer_thread:
            cls._writer_thread.join(timeout=5.0)
        cls._writer_thread = None
        for inst in cls._instance_refs:
            try:
                if inst._conn:
                    inst._conn.close()
            except Exception:
                pass
            inst._conn = None
        cls._instance_refs.clear()

    @classmethod
    def _writer_loop(cls):
        conn = None
        try:
            conn = sqlite3.connect(Config.DB_PATH, timeout=30.0, isolation_level=None)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA busy_timeout=30000")
            conn.execute("PRAGMA temp_store=MEMORY")
            conn.execute("BEGIN")
            pending_count = 0
            last_commit = time.time()

            while True:
                try:
                    item = cls._write_queue.get(timeout=0.2)
                except queue.Empty:
                    if pending_count > 0 and (time.time() - last_commit) > 0.3:
                        try:
                            conn.execute("COMMIT")
                            conn.execute("BEGIN")
                        except Exception as e:
                            print(f"[DB] commit error: {e}")
                            try:
                                conn.execute("ROLLBACK")
                            except Exception:
                                pass
                            try:
                                conn.execute("BEGIN")
                            except Exception:
                                pass
                        pending_count = 0
                        last_commit = time.time()
                    continue

                if item and isinstance(item, tuple) and item[0] == "__STOP__":
                    try:
                        conn.execute("COMMIT")
                    except Exception:
                        pass
                    break

                if not item or len(item) < 2:
                    continue
                sql, params, result_slot = item
                try:
                    cursor = conn.cursor()
                    cursor.execute(sql, params or ())
                    lastrowid = cursor.lastrowid
                    rowcount = cursor.rowcount
                    pending_count += 1
                    need_commit = (
                        pending_count >= 50
                        or (time.time() - last_commit) > 0.5
                        or (result_slot is not None)
                    )
                    if need_commit:
                        conn.execute("COMMIT")
                        conn.execute("BEGIN")
                        pending_count = 0
                        last_commit = time.time()
                    if result_slot is not None:
                        try:
                            result_slot["ok"] = True
                            result_slot["lastrowid"] = lastrowid
                            result_slot["rowcount"] = rowcount
                        except Exception:
                            pass
                except Exception as e:
                    print(f"[DB] write error (retry once): {e}")
                    try:
                        conn.execute("ROLLBACK")
                    except Exception:
                        pass
                    try:
                        conn.execute("BEGIN")
                        cursor = conn.cursor()
                        cursor.execute(sql, params or ())
                        lastrowid = cursor.lastrowid
                        rowcount = cursor.rowcount
                        conn.execute("COMMIT")
                        conn.execute("BEGIN")
                        pending_count = 0
                        last_commit = time.time()
                        if result_slot is not None:
                            result_slot["ok"] = True
                            result_slot["lastrowid"] = lastrowid
                            result_slot["rowcount"] = rowcount
                    except Exception as e2:
                        print(f"[DB] write retry failed: {e2}")
                        if result_slot is not None:
                            result_slot["ok"] = False
                            result_slot["error"] = str(e2)
        finally:
            if conn:
                try:
                    conn.close()
                except Exception:
                    pass

    def __init__(self, db_path=None):
        self.db_path = db_path or Config.DB_PATH
        self._local = threading.local()
        Config.ensure_dirs()
        AlertDatabase._ensure_writer_thread()
        AlertDatabase._instance_refs.append(self)
        self._init_db()

    def _get_conn(self):
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(self.db_path, timeout=30.0, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            try:
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("PRAGMA synchronous=NORMAL")
                conn.execute("PRAGMA busy_timeout=30000")
                conn.execute("PRAGMA temp_store=MEMORY")
            except Exception:
                pass
            self._local.conn = conn
        return conn

    def _execute_write(self, sql, params=None, need_result=True):
        AlertDatabase._ensure_writer_thread()
        if not AlertDatabase._write_thread_started or AlertDatabase._write_queue is None:
            conn = self._get_conn()
            cur = conn.cursor()
            cur.execute(sql, params or ())
            conn.commit()
            return {"lastrowid": cur.lastrowid, "rowcount": cur.rowcount}
        result_slot = {"ok": False} if need_result else None
        AlertDatabase._write_queue.put((sql, params or (), result_slot))
        if need_result:
            deadline = time.time() + 30.0
            while time.time() < deadline:
                if result_slot.get("ok"):
                    return result_slot
                if result_slot.get("error"):
                    raise RuntimeError(result_slot["error"])
                time.sleep(0.01)
            return result_slot
        return None

    def _column_exists(self, table, column):
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute(f"PRAGMA table_info({table})")
        cols = [row[1] for row in cursor.fetchall()]
        return column in cols

    def _ensure_column(self, table, column, definition):
        if not self._column_exists(table, column):
            conn = self._get_conn()
            cursor = conn.cursor()
            try:
                cursor.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
                conn.commit()
            except sqlite3.OperationalError:
                pass

    def _init_db(self):
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS alerts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL,
                similarity REAL NOT NULL,
                threshold REAL NOT NULL,
                recent_similarities TEXT,
                process_tree_json TEXT,
                process_count INTEGER,
                acknowledged INTEGER DEFAULT 0,
                acknowledged_at TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS metrics (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL,
                similarity REAL NOT NULL,
                is_baseline_period INTEGER DEFAULT 0,
                is_anomaly INTEGER DEFAULT 0
            )
        """)
        self._ensure_column("alerts", "category_key", "TEXT")
        self._ensure_column("alerts", "category_label", "TEXT")
        self._ensure_column("alerts", "fingerprint_json", "TEXT")

        self._ensure_column("alerts", "severity", "TEXT DEFAULT 'warning'")
        self._ensure_column("alerts", "collab_decision", "TEXT")
        self._ensure_column("alerts", "collab_peer_agreement", "REAL")
        self._ensure_column("alerts", "collab_peer_count", "INTEGER DEFAULT 0")
        self._ensure_column("alerts", "collab_note", "TEXT")
        self._ensure_column("alerts", "network_json", "TEXT")
        self._ensure_column("alerts", "network_count", "INTEGER DEFAULT 0")
        self._ensure_column("alerts", "spectrogram_path", "TEXT")
        self._ensure_column("alerts", "node_id", "TEXT")

        self._ensure_column("metrics", "is_idle", "INTEGER DEFAULT 0")
        self._ensure_column("metrics", "cpu_percent", "REAL")
        self._ensure_column("metrics", "disk_kbps", "REAL")
        self._ensure_column("metrics", "state", "TEXT")
        self._ensure_column("metrics", "severity", "TEXT")

        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_alerts_timestamp ON alerts(timestamp)
        """)
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_metrics_timestamp ON metrics(timestamp)
        """)
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_alerts_category ON alerts(category_key)
        """)
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_alerts_severity ON alerts(severity)
        """)
        conn.commit()

    def insert_alert(
        self,
        similarity,
        threshold,
        recent_similarities,
        process_tree_json,
        process_count,
        category_key=None,
        category_label=None,
        fingerprint_json=None,
        severity="warning",
        collab_decision=None,
        collab_peer_agreement=None,
        collab_peer_count=None,
        collab_note=None,
        network_json=None,
        network_count=None,
        spectrogram_path=None,
        node_id=None,
    ):
        now = datetime.now().isoformat(timespec="seconds")
        recent_json = json.dumps(recent_similarities) if isinstance(recent_similarities, list) else recent_similarities
        fingerprint_payload = json.dumps(fingerprint_json, ensure_ascii=False) if isinstance(fingerprint_json, (dict, list)) else fingerprint_json
        network_payload = json.dumps(network_json, ensure_ascii=False) if isinstance(network_json, (dict, list)) else network_json

        sql = """
            INSERT INTO alerts (
                timestamp, similarity, threshold, recent_similarities,
                process_tree_json, process_count,
                category_key, category_label, fingerprint_json,
                severity, collab_decision, collab_peer_agreement,
                collab_peer_count, collab_note,
                network_json, network_count, spectrogram_path, node_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """
        params = (
            now, similarity, threshold, recent_json,
            process_tree_json, process_count,
            category_key, category_label, fingerprint_payload,
            severity, collab_decision, collab_peer_agreement,
            collab_peer_count, collab_note,
            network_payload, network_count, spectrogram_path, node_id,
        )
        result = self._execute_write(sql, params, need_result=True)
        return int(result.get("lastrowid") or 0)

    def insert_metric(
        self,
        similarity,
        is_baseline_period=False,
        is_anomaly=False,
        is_idle=False,
        cpu_percent=None,
        disk_kbps=None,
        state=None,
        severity=None,
    ):
        now = datetime.now().isoformat(timespec="seconds")
        sql = """
            INSERT INTO metrics (timestamp, similarity, is_baseline_period, is_anomaly,
                                is_idle, cpu_percent, disk_kbps, state, severity)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """
        params = (
            now, similarity,
            1 if is_baseline_period else 0,
            1 if is_anomaly else 0,
            1 if is_idle else 0,
            cpu_percent, disk_kbps, state, severity,
        )
        self._execute_write(sql, params, need_result=False)

    def query_alerts(self, limit=100, offset=0, acknowledged=None, category=None, severity=None):
        conn = self._get_conn()
        cursor = conn.cursor()
        sql = "SELECT * FROM alerts"
        params = []
        conds = []
        if acknowledged is not None:
            conds.append("acknowledged = ?")
            params.append(1 if acknowledged else 0)
        if category:
            conds.append("category_key = ?")
            params.append(category)
        if severity:
            conds.append("severity = ?")
            params.append(severity)
        if conds:
            sql += " WHERE " + " AND ".join(conds)
        sql += " ORDER BY id DESC LIMIT ? OFFSET ?"
        params.extend([limit, offset])
        cursor.execute(sql, params)
        rows = cursor.fetchall()
        return [dict(r) for r in rows]

    def query_metrics(self, limit=1000):
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute("""
            SELECT * FROM metrics ORDER BY id DESC LIMIT ?
        """, (limit,))
        rows = cursor.fetchall()
        return [dict(r) for r in rows]

    def acknowledge_alert(self, alert_id):
        now = datetime.now().isoformat(timespec="seconds")
        sql = "UPDATE alerts SET acknowledged = 1, acknowledged_at = ? WHERE id = ?"
        result = self._execute_write(sql, (now, alert_id), need_result=True)
        return int(result.get("rowcount") or 0) > 0

    def update_spectrogram_path(self, alert_id, spectrogram_path):
        sql = "UPDATE alerts SET spectrogram_path = ? WHERE id = ?"
        result = self._execute_write(sql, (spectrogram_path, alert_id), need_result=True)
        return int(result.get("rowcount") or 0) > 0

    def get_last_alert(self):
        alerts = self.query_alerts(limit=1)
        return alerts[0] if alerts else None

    def get_alert_by_id(self, alert_id):
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM alerts WHERE id = ?", (alert_id,))
        row = cursor.fetchone()
        return dict(row) if row else None

    def get_alerts_count(self, acknowledged=None, category=None, severity=None):
        conn = self._get_conn()
        cursor = conn.cursor()
        sql = "SELECT COUNT(*) FROM alerts"
        params = []
        conds = []
        if acknowledged is not None:
            conds.append("acknowledged = ?")
            params.append(1 if acknowledged else 0)
        if category:
            conds.append("category_key = ?")
            params.append(category)
        if severity:
            conds.append("severity = ?")
            params.append(severity)
        if conds:
            sql += " WHERE " + " AND ".join(conds)
        cursor.execute(sql, params)
        return cursor.fetchone()[0]

    def get_category_counts(self):
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute("""
            SELECT COALESCE(category_key, 'unknown') AS key, COUNT(*) AS c
            FROM alerts GROUP BY category_key
        """)
        return {row[0]: row[1] for row in cursor.fetchall()}

    def get_severity_counts(self):
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute("""
            SELECT COALESCE(severity, 'warning') AS key, COUNT(*) AS c
            FROM alerts GROUP BY severity
        """)
        return {row[0]: row[1] for row in cursor.fetchall()}

    def get_decision_counts(self):
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute("""
            SELECT COALESCE(collab_decision, 'unknown') AS key, COUNT(*) AS c
            FROM alerts GROUP BY collab_decision
        """)
        return {row[0]: row[1] for row in cursor.fetchall()}

    def close(self):
        conn = getattr(self._local, "conn", None)
        if conn:
            try:
                conn.close()
            except Exception:
                pass
            self._local.conn = None
