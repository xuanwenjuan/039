import os
import time
import numpy as np
from datetime import datetime
from .config import Config

try:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib import rcParams
    rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "DejaVu Sans"]
    rcParams["axes.unicode_minus"] = False
    MATPLOTLIB_AVAILABLE = True
except ImportError:
    MATPLOTLIB_AVAILABLE = False


class ForensicsExporter:
    def __init__(self, sample_rate=None, dpi=None):
        self.sample_rate = sample_rate or Config.SAMPLE_RATE
        self.dpi = dpi or Config.EXPORT_DPI
        Config.ensure_dirs()

    def _format_ts(self, ts):
        return datetime.fromtimestamp(ts).strftime("%H:%M:%S")

    def export_spectrogram_png(
        self,
        spectrogram_db,
        timestamps,
        annotations=None,
        alert_id=None,
        output_path=None,
        title=None,
        similarity_series=None,
    ):
        if not MATPLOTLIB_AVAILABLE:
            raise ImportError("matplotlib is required for forensics export")

        if spectrogram_db is None or spectrogram_db.size == 0:
            raise ValueError("Empty spectrogram data")

        if output_path is None:
            ts_tag = datetime.now().strftime("%Y%m%d_%H%M%S")
            if alert_id:
                fname = f"spectrogram_alert_{alert_id}_{ts_tag}.png"
            else:
                fname = f"spectrogram_{ts_tag}.png"
            output_path = os.path.join(Config.EXPORT_DIR, fname)

        output_path = os.path.abspath(output_path)
        os.makedirs(os.path.dirname(output_path), exist_ok=True)

        n_bins, n_frames = spectrogram_db.shape
        freqs = np.linspace(0, self.sample_rate / 2, n_bins) / 1000.0
        t_rel = timestamps - timestamps[0]

        nrows = 2 if similarity_series is not None else 1
        height = 5 + (2 if similarity_series is not None else 0)
        fig, axes = plt.subplots(nrows=nrows, ncols=1, figsize=(18, height), sharex=True, dpi=self.dpi)
        if nrows == 1:
            axes = [axes]

        ax_spec = axes[0]
        vmin = max(np.percentile(spectrogram_db, 5), -100)
        vmax = np.percentile(spectrogram_db, 95)
        im = ax_spec.imshow(
            spectrogram_db,
            aspect="auto",
            origin="lower",
            extent=[t_rel[0], t_rel[-1], freqs[0], freqs[-1]],
            cmap="viridis",
            vmin=vmin,
            vmax=vmax,
        )
        cbar = fig.colorbar(im, ax=ax_spec)
        cbar.set_label("幅度 (dB)")

        ax_spec.set_ylabel("频率 (kHz)")
        if title:
            ax_spec.set_title(title, fontsize=14, fontweight="bold")
        else:
            ax_spec.set_title(
                f"频谱图回放 - {self._format_ts(timestamps[0])} 至 {self._format_ts(timestamps[-1])}",
                fontsize=14,
                fontweight="bold",
            )

        bands = [
            (8, 10, "加密勒索频带 (8-10kHz)"),
            (14, 16, "批量读取频带 (14-16kHz)"),
        ]
        for lo, hi, label in bands:
            ax_spec.axhline(lo, color="red", linestyle="--", linewidth=1, alpha=0.7)
            ax_spec.axhline(hi, color="red", linestyle="--", linewidth=1, alpha=0.7)
            ax_spec.text(
                t_rel[-1] * 0.98,
                (lo + hi) / 2,
                label,
                color="red",
                fontsize=9,
                ha="right",
                va="center",
                bbox=dict(facecolor="white", alpha=0.8, edgecolor="none", pad=1),
            )

        if annotations:
            for idx, ann in enumerate(annotations):
                if ann and idx < len(t_rel):
                    t = t_rel[idx]
                    ax_spec.axvline(t, color="orange", linestyle=":", linewidth=1.2, alpha=0.8)
                    ax_spec.text(
                        t + 0.2,
                        freqs[-1] * 0.95,
                        ann,
                        rotation=90,
                        va="top",
                        fontsize=8,
                        color="orange",
                        bbox=dict(facecolor="white", alpha=0.8, edgecolor="none", pad=1),
                    )

        if similarity_series is not None and nrows > 1:
            ax_sim = axes[1]
            sim_len = min(len(similarity_series), len(t_rel))
            ax_sim.plot(t_rel[:sim_len], similarity_series[:sim_len], color="tab:blue", linewidth=1.5, label="余弦相似度")
            ax_sim.axhline(Config.SIMILARITY_THRESHOLD, color="red", linestyle="--", linewidth=1.2, label=f"阈值 {Config.SIMILARITY_THRESHOLD}")
            ax_sim.set_ylim(0, 1.05)
            ax_sim.set_ylabel("相似度")
            ax_sim.set_xlabel("时间 (秒)")
            ax_sim.grid(True, alpha=0.3)
            ax_sim.legend(loc="upper right")

        info_lines = [
            f"生成时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
            f"采样率: {self.sample_rate} Hz",
            f"FFT: {Config.N_FFT}, HOP: {Config.HOP_LENGTH}",
            f"时长: {t_rel[-1] - t_rel[0]:.1f}s",
            f"分辨率: {n_bins} 频点 × {n_frames} 帧",
        ]
        if alert_id:
            info_lines.insert(0, f"告警 ID: {alert_id}")

        fig.text(
            0.01,
            0.02,
            " | ".join(info_lines),
            fontsize=9,
            color="#555",
            va="bottom",
            ha="left",
        )

        plt.tight_layout(rect=[0, 0.04, 1, 0.98])
        plt.savefig(output_path, dpi=self.dpi, bbox_inches="tight")
        plt.close(fig)

        return output_path
