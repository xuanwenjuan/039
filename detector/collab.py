import time
import json
import threading
import socket
import uuid
from collections import deque

try:
    import zmq
    import numpy as np
    ZMQ_AVAILABLE = True
except ImportError:
    ZMQ_AVAILABLE = False

from .config import Config


class CollaborativeDetector:
    MODE_STANDALONE = "standalone"
    MODE_PEER = "peer"

    DECISION_UNKNOWN = "unknown"
    DECISION_SINGLE = "single"
    DECISION_COINCIDE = "coincide"

    def __init__(
        self,
        enable=False,
        peer_address=None,
        port=None,
        pub_port=None,
        feature_dim=None,
        sync_threshold=None,
        time_window=None,
    ):
        self.enabled = bool(enable)
        self.mode = self.MODE_PEER if self.enabled else self.MODE_STANDALONE
        self.peer_address = peer_address
        self.port = port or Config.COLLAB_PORT
        self.pub_port = pub_port or Config.COLLAB_PUB_PORT
        self.feature_dim = feature_dim or Config.COLLAB_FEATURE_DIM
        self.sync_threshold = sync_threshold or Config.COLLAB_PEER_SYNC_THRESHOLD
        self.time_window = time_window or Config.COLLAB_TIME_WINDOW_SECONDS

        self.node_id = f"{socket.gethostname()}-{uuid.uuid4().hex[:8]}"
        self._ctx = None
        self._sub_socket = None
        self._pub_socket = None
        self._receiver_thread = None
        self._running = False
        self._peer_features = deque(maxlen=200)
        self._peer_lock = threading.Lock()
        self._last_peer_heartbeat = 0.0

        if self.enabled and not ZMQ_AVAILABLE:
            print("[Collab] 未安装 pyzmq 依赖，双机协同已禁用。请运行: pip install pyzmq")
            self.enabled = False
            self.mode = self.MODE_STANDALONE
        elif self.enabled:
            self._init_sockets()

    def _init_sockets(self):
        try:
            self._ctx = zmq.Context.instance()
            self._sub_socket = self._ctx.socket(zmq.SUB)
            self._sub_socket.setsockopt(zmq.RCVHWM, 100)
            self._sub_socket.setsockopt(zmq.LINGER, 0)

            if self.peer_address:
                connect_addr = f"tcp://{self.peer_address}:{self.pub_port}"
                self._sub_socket.connect(connect_addr)
                self._sub_socket.setsockopt_string(zmq.SUBSCRIBE, "")
            else:
                self._sub_socket.bind(f"tcp://*:{self.pub_port}")
                self._sub_socket.setsockopt_string(zmq.SUBSCRIBE, "")

            self._pub_socket = self._ctx.socket(zmq.PUB)
            self._pub_socket.setsockopt(zmq.SNDHWM, 100)
            self._pub_socket.setsockopt(zmq.LINGER, 0)
            if self.peer_address:
                self._pub_socket.bind(f"tcp://*:{self.pub_port}")
            else:
                self._pub_socket.bind(f"tcp://*:{self.pub_port}")

            self._running = True
            self._receiver_thread = threading.Thread(target=self._receive_loop, daemon=True)
            self._receiver_thread.start()
            return True
        except Exception as e:
            print(f"[Collab] 初始化 ZeroMQ 失败: {e}，将运行在独立模式")
            self.enabled = False
            self.mode = self.MODE_STANDALONE
            return False

    def _receive_loop(self):
        while self._running:
            try:
                raw = self._sub_socket.recv_string(flags=zmq.NOBLOCK)
                msg = json.loads(raw)
                if msg.get("node_id") == self.node_id:
                    continue
                self._handle_message(msg)
            except zmq.Again:
                time.sleep(0.05)
            except Exception as e:
                time.sleep(0.2)

    def _handle_message(self, msg):
        msg_type = msg.get("type")
        if msg_type == "feature":
            with self._peer_lock:
                self._peer_features.append({
                    "ts": msg.get("ts", time.time()),
                    "node_id": msg.get("node_id"),
                    "feature": np.array(msg.get("feature", []), dtype=np.float32),
                    "similarity": msg.get("similarity"),
                })
                self._last_peer_heartbeat = time.time()
        elif msg_type == "heartbeat":
            self._last_peer_heartbeat = time.time()

    def _reduce_feature(self, full_spectrum):
        if len(full_spectrum) <= self.feature_dim:
            return full_spectrum
        step = len(full_spectrum) // self.feature_dim
        reduced = full_spectrum[: step * self.feature_dim].reshape(self.feature_dim, step).mean(axis=1)
        return reduced / (np.linalg.norm(reduced) + 1e-12)

    def publish_feature(self, spectrum_vector, similarity, is_anomaly=False):
        if not self.enabled:
            return
        try:
            reduced = self._reduce_feature(spectrum_vector)
            msg = {
                "type": "feature",
                "ts": time.time(),
                "node_id": self.node_id,
                "feature": [round(float(x), 6) for x in reduced],
                "similarity": round(float(similarity), 6),
                "is_anomaly": bool(is_anomaly),
            }
            self._pub_socket.send_string(json.dumps(msg, ensure_ascii=False))
        except Exception:
            pass

    def publish_heartbeat(self):
        if not self.enabled:
            return
        try:
            msg = {
                "type": "heartbeat",
                "ts": time.time(),
                "node_id": self.node_id,
            }
            self._pub_socket.send_string(json.dumps(msg, ensure_ascii=False))
        except Exception:
            pass

    def _cosine_sim(self, a, b):
        if len(a) != len(b):
            return 0.0
        dot = float(np.dot(a, b))
        na = float(np.linalg.norm(a)) + 1e-12
        nb = float(np.linalg.norm(b)) + 1e-12
        return dot / (na * nb)

    def evaluate_decision(self, my_spectrum, my_similarity, is_local_anomaly):
        if not self.enabled or not is_local_anomaly:
            return {
                "decision": self.DECISION_UNKNOWN,
                "severity": "warning",
                "peer_agreement": None,
                "peer_count": 0,
            }

        my_feature = self._reduce_feature(my_spectrum)
        now = time.time()
        peer_count = 0
        max_peer_sim = 0.0

        with self._peer_lock:
            recent = [
                f for f in self._peer_features
                if (now - f["ts"]) <= self.time_window
            ]
            for pf in recent:
                sim = self._cosine_sim(my_feature, pf["feature"])
                if sim > max_peer_sim:
                    max_peer_sim = sim
                if sim >= self.sync_threshold:
                    peer_count += 1

        peer_online = (now - self._last_peer_heartbeat) <= self.time_window * 3

        if not peer_online:
            return {
                "decision": self.DECISION_SINGLE,
                "severity": "critical",
                "peer_agreement": round(float(max_peer_sim), 4),
                "peer_count": 0,
                "note": "peer_offline",
            }

        if peer_count >= 1:
            return {
                "decision": self.DECISION_COINCIDE,
                "severity": "info",
                "peer_agreement": round(float(max_peer_sim), 4),
                "peer_count": peer_count,
                "note": "environment_noise_suppressed",
            }

        return {
            "decision": self.DECISION_SINGLE,
            "severity": "critical",
            "peer_agreement": round(float(max_peer_sim), 4),
            "peer_count": 0,
            "note": "single_machine_detection",
        }

    def close(self):
        self._running = False
        if self._receiver_thread:
            self._receiver_thread.join(timeout=1.0)
        try:
            if self._sub_socket:
                self._sub_socket.close()
            if self._pub_socket:
                self._pub_socket.close()
        except Exception:
            pass
        self._peer_features.clear()

    @property
    def peer_available(self):
        if not self.enabled:
            return False
        return (time.time() - self._last_peer_heartbeat) <= self.time_window * 3
