import os


class Config:
    BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    DATA_DIR = os.path.join(BASE_DIR, "data")

    SAMPLE_RATE = 44100
    CHANNELS = 2
    FORMAT = "int16"
    CHUNK_SIZE = 1024

    BASELINE_DURATION = 60

    WINDOW_SECONDS = 1.0
    STEP_SECONDS = 0.5

    N_FFT = 2048
    HOP_LENGTH = 512

    SIMILARITY_THRESHOLD = 0.7
    ANOMALY_WINDOW_COUNT = 3

    DB_PATH = os.path.join(DATA_DIR, "alerts.db")

    @classmethod
    def ensure_dirs(cls):
        os.makedirs(cls.DATA_DIR, exist_ok=True)
