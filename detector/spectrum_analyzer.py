import numpy as np
from scipy.signal import stft
from .config import Config


class SpectrumAnalyzer:
    def __init__(self, sample_rate=None, n_fft=None, hop_length=None):
        self.sample_rate = sample_rate or Config.SAMPLE_RATE
        self.n_fft = n_fft or Config.N_FFT
        self.hop_length = hop_length or Config.HOP_LENGTH

    def compute_stft(self, audio):
        f, t, Zxx = stft(
            audio,
            fs=self.sample_rate,
            nperseg=self.n_fft,
            noverlap=self.n_fft - self.hop_length,
            nfft=self.n_fft,
        )
        magnitude = np.abs(Zxx)
        return f, t, magnitude

    def compute_spectrum_vector(self, audio):
        _, _, magnitude = self.compute_stft(audio)
        spectrum = magnitude.mean(axis=1)
        spectrum = spectrum / (np.linalg.norm(spectrum) + 1e-12)
        return spectrum.astype(np.float32)

    def compute_spectrogram(self, audio):
        _, _, magnitude = self.compute_stft(audio)
        spec_db = 20 * np.log10(magnitude + 1e-12)
        return spec_db.astype(np.float32)

    @staticmethod
    def cosine_similarity(vec_a, vec_b):
        dot = np.dot(vec_a, vec_b)
        norm_a = np.linalg.norm(vec_a) + 1e-12
        norm_b = np.linalg.norm(vec_b) + 1e-12
        return float(dot / (norm_a * norm_b))
