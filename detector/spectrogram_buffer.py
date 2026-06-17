import numpy as np
from collections import deque
import time
from .config import Config


class SpectrogramBuffer:
    def __init__(self, duration_seconds=None, step_seconds=None, freq_bins=None):
        self.duration = duration_seconds or Config.SPECTROGRAM_BUFFER_SECONDS
        self.step_seconds = step_seconds or Config.STEP_SECONDS
        self.n_bins = freq_bins or (Config.N_FFT // 2 + 1)
        self.max_frames = int(self.duration / self.step_seconds)
        self._frames = deque(maxlen=self.max_frames)
        self._timestamps = deque(maxlen=self.max_frames)
        self._annotations = deque(maxlen=self.max_frames)

    def append(self, spectrum_db, annotation=None):
        self._frames.append(spectrum_db.astype(np.float32))
        self._timestamps.append(time.time())
        self._annotations.append(annotation)

    def get_data(self):
        if not self._frames:
            return None, None, None
        spec = np.stack(list(self._frames), axis=1)
        ts = np.array(list(self._timestamps), dtype=np.float64)
        anns = list(self._annotations)
        return spec, ts, anns

    @property
    def is_full(self):
        return len(self._frames) >= self.max_frames

    def clear(self):
        self._frames.clear()
        self._timestamps.clear()
        self._annotations.clear()
