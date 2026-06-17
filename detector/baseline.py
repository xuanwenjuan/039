import numpy as np
from .config import Config
from .spectrum_analyzer import SpectrumAnalyzer


class BaselineManager:
    def __init__(self, spectrum_analyzer=None, baseline_duration=None):
        self.spectrum_analyzer = spectrum_analyzer or SpectrumAnalyzer()
        self.baseline_duration = baseline_duration or Config.BASELINE_DURATION
        self._spectra_buffer = []
        self._baseline_vector = None
        self._is_ready = False

    @property
    def is_ready(self):
        return self._is_ready

    @property
    def baseline_vector(self):
        return self._baseline_vector

    @property
    def progress(self):
        if self._is_ready:
            return 1.0
        progress = len(self._spectra_buffer) * Config.STEP_SECONDS / self.baseline_duration
        return min(progress, 0.999)

    def add_spectrum(self, spectrum):
        if self._is_ready:
            return False
        self._spectra_buffer.append(spectrum.copy())
        current_elapsed = len(self._spectra_buffer) * Config.STEP_SECONDS
        if current_elapsed >= self.baseline_duration:
            self._compute_baseline()
            self._is_ready = True
        return True

    def _compute_baseline(self):
        stacked = np.stack(self._spectra_buffer, axis=0)
        baseline = np.median(stacked, axis=0)
        baseline = baseline / (np.linalg.norm(baseline) + 1e-12)
        self._baseline_vector = baseline.astype(np.float32)
        self._spectra_buffer = []

    def similarity(self, spectrum):
        if not self._is_ready:
            raise RuntimeError("Baseline is not ready yet.")
        return SpectrumAnalyzer.cosine_similarity(self._baseline_vector, spectrum)

    def reset(self):
        self._spectra_buffer = []
        self._baseline_vector = None
        self._is_ready = False
