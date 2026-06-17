from collections import deque
from .config import Config


class AnomalyDetector:
    def __init__(self, threshold=None, window_count=None):
        self.threshold = threshold if threshold is not None else Config.SIMILARITY_THRESHOLD
        self.window_count = window_count or Config.ANOMALY_WINDOW_COUNT
        self._recent_similarities = deque(maxlen=self.window_count)
        self._consecutive_anomalies = 0

    @property
    def recent_similarities(self):
        return list(self._recent_similarities)

    def reset(self):
        self._recent_similarities.clear()
        self._consecutive_anomalies = 0

    def check(self, similarity):
        self._recent_similarities.append(similarity)
        if similarity < self.threshold:
            self._consecutive_anomalies += 1
        else:
            self._consecutive_anomalies = 0

        if len(self._recent_similarities) >= self.window_count:
            below = all(s < self.threshold for s in list(self._recent_similarities)[-self.window_count:])
            if below and self._consecutive_anomalies >= self.window_count:
                return True
        return False

    def current_status(self):
        return {
            "last_similarity": self._recent_similarities[-1] if self._recent_similarities else None,
            "recent_similarities": list(self._recent_similarities),
            "consecutive_anomalies": self._consecutive_anomalies,
            "threshold": self.threshold,
            "anomaly_window": self.window_count,
        }
