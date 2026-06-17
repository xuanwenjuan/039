import numpy as np
from .config import Config


class FingerprintClassifier:
    CATEGORIES = Config.ALERT_CATEGORIES

    def __init__(self, sample_rate=None, bands=None, snr_db=None):
        self.sample_rate = sample_rate or Config.SAMPLE_RATE
        self.bands = bands or Config.FINGERPRINT_BANDS
        self.snr_db = snr_db or Config.FINGERPRINT_BAND_SNR_DB

    def _freq_band_mask(self, freqs, low_hz, high_hz):
        return (freqs >= low_hz) & (freqs <= high_hz)

    def _band_energy_db(self, magnitude_spectrum, freqs, low_hz, high_hz):
        mask = self._freq_band_mask(freqs, low_hz, high_hz)
        if not np.any(mask):
            return -120.0
        band_power = np.mean(magnitude_spectrum[mask] ** 2) + 1e-18
        return 10.0 * np.log10(band_power)

    def _noise_floor_db(self, magnitude_spectrum, freqs, exclude_bands):
        mask = np.ones_like(freqs, dtype=bool)
        for low, high in exclude_bands:
            mask &= ~self._freq_band_mask(freqs, low, high)
        if not np.any(mask):
            return -120.0
        floor_power = np.median(magnitude_spectrum[mask] ** 2) + 1e-18
        return 10.0 * np.log10(floor_power)

    def analyze_bands(self, audio):
        from scipy.signal import stft
        f, _, Zxx = stft(
            audio,
            fs=self.sample_rate,
            nperseg=Config.N_FFT,
            noverlap=Config.N_FFT - Config.HOP_LENGTH,
            nfft=Config.N_FFT,
        )
        magnitude = np.abs(Zxx).mean(axis=1)

        exclude = [tuple(v) for v in self.bands.values()]
        noise_db = self._noise_floor_db(magnitude, f, exclude)

        results = {}
        for name, (low, high) in self.bands.items():
            band_db = self._band_energy_db(magnitude, f, low, high)
            snr = band_db - noise_db
            results[name] = {
                "low_hz": low,
                "high_hz": high,
                "band_db": round(float(band_db), 3),
                "noise_db": round(float(noise_db), 3),
                "snr_db": round(float(snr), 3),
                "triggered": bool(snr >= self.snr_db),
            }
        return results

    def classify(self, audio):
        band_report = self.analyze_bands(audio)
        ransomware_hit = band_report.get("ransomware", {}).get("triggered", False)
        bulk_hit = band_report.get("bulk_read", {}).get("triggered", False)

        if ransomware_hit and bulk_hit:
            r_snr = band_report["ransomware"]["snr_db"]
            b_snr = band_report["bulk_read"]["snr_db"]
            category = "ransomware" if r_snr >= b_snr else "bulk_read"
        elif ransomware_hit:
            category = "ransomware"
        elif bulk_hit:
            category = "bulk_read"
        else:
            category = "unknown"

        return {
            "category_key": category,
            "category_label": self.CATEGORIES.get(category, "未知异常"),
            "bands": band_report,
            "snr_threshold_db": self.snr_db,
        }
