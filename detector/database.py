import sqlite3
import os
import json
from datetime import datetime
from .config import Config


class AlertDatabase:
    def __init__(self, db_path=None):
        self.db_path = db_path or Config.DB_PATH
        self._conn = None
        Config.ensure_dirs()
        self._init_db()

    def _get_conn(self):
        if self._conn is None:
            self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
            self._conn.row_factory = sqlite3.Row
        return self._conn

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
        conn = self._get_conn()
        cursor = conn.cursor()
        now = datetime.now().isoformat(timespec="seconds")
        recent_json = json.dumps(recent_similarities) if isinstance(recent_similarities, list) else recent_similarities
        fingerprint_payload = json.dumps(fingerprint_json, ensure_ascii=False) if isinstance(fingerprint_json, (dict, list)) else fingerprint_json
        network_payload = json.dumps(network_json, ensure_ascii=False) if isinstance(network_json, (dict, list)) else network_json

        cursor.execute("""
            INSERT INTO alerts (
                timestamp, similarity, threshold, recent_similarities,
                process_tree_json, process_count,
                category_key, category_label, fingerprint_json,
                severity, collab_decision, collab_peer_agreement,
                collab_peer_count, collab_note,
                network_json, network_count, spectrogram_path, node_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            now, similarity, threshold, recent_json,
            process_tree_json, process_count,
            category_key, category_label, fingerprint_payload,
            severity, collab_decision, collab_peer_agreement,
            collab_peer_count, collab_note,
            network_payload, network_count, spectrogram_path, node_id,
        ))
        conn.commit()
        return cursor.lastrowid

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
        conn = self._get_conn()
        cursor = conn.cursor()
        now = datetime.now().isoformat(timespec="seconds")
        cursor.execute("""
            INSERT INTO metrics (timestamp, similarity, is_baseline_period, is_anomaly,
                                is_idle, cpu_percent, disk_kbps, state, severity)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            now, similarity,
            1 if is_baseline_period else 0,
            1 if is_anomaly else 0,
            1 if is_idle else 0,
            cpu_percent, disk_kbps, state, severity,
        ))
        conn.commit()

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
        conn = self._get_conn()
        cursor = conn.cursor()
        now = datetime.now().isoformat(timespec="seconds")
        cursor.execute("""
            UPDATE alerts SET acknowledged = 1, acknowledged_at = ? WHERE id = ?
        """, (now, alert_id))
        conn.commit()
        return cursor.rowcount > 0

    def update_spectrogram_path(self, alert_id, spectrogram_path):
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute("""
            UPDATE alerts SET spectrogram_path = ? WHERE id = ?
        """, (spectrogram_path, alert_id))
        conn.commit()
        return cursor.rowcount > 0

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
        if self._conn:
            self._conn.close()
            self._conn = None
