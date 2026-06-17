import os


class Config:
    BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    DATA_DIR = os.path.join(BASE_DIR, "data")
    EXPORT_DIR = os.path.join(DATA_DIR, "exports")

    SAMPLE_RATE = 44100
    CHANNELS = 2
    FORMAT = "int16"
    CHUNK_SIZE = 1024

    CHUNK_MIN = 512
    CHUNK_MAX = 8192
    OVERFLOW_ADAPT_THRESHOLD = 3
    UNDERFLOW_ADAPT_THRESHOLD = 10
    BUFFER_QUEUE_MAXSIZE = 400
    SILENCE_PAD_ON_UNDERRUN = True

    SAMPLE_RATE_IDLE = 8000
    CHUNK_SIZE_IDLE = 512

    BASELINE_DURATION = 60

    WINDOW_SECONDS = 1.0
    STEP_SECONDS = 0.5

    N_FFT = 2048
    HOP_LENGTH = 512

    SIMILARITY_THRESHOLD = 0.7
    ANOMALY_WINDOW_COUNT = 3

    DB_PATH = os.path.join(DATA_DIR, "alerts.db")
    LOG_PATH = os.path.join(DATA_DIR, "detector.log.jsonl")

    IDLE_CPU_THRESHOLD = 5.0
    IDLE_DISK_THRESHOLD_KB = 50.0
    IDLE_TRIGGER_SECONDS = 120

    FINGERPRINT_BANDS = {
        "ransomware": (8000.0, 10000.0),
        "bulk_read": (14000.0, 16000.0),
    }
    FINGERPRINT_BAND_SNR_DB = 6.0

    ALERT_CATEGORIES = {
        "ransomware": "加密勒索特征",
        "bulk_read": "大批量压缩读取",
        "unknown": "未知异常",
    }

    ALERT_SEVERITY = {
        "info": "信息",
        "warning": "警告",
        "critical": "严重",
    }

    COLLAB_PORT = 5555
    COLLAB_PUB_PORT = 5556
    COLLAB_PEER_SYNC_THRESHOLD = 0.85
    COLLAB_TIME_WINDOW_SECONDS = 5.0
    COLLAB_FEATURE_DIM = 32

    SPECTROGRAM_BUFFER_SECONDS = 60
    EXPORT_DPI = 150

    @classmethod
    def ensure_dirs(cls):
        os.makedirs(cls.DATA_DIR, exist_ok=True)
        os.makedirs(cls.EXPORT_DIR, exist_ok=True)
