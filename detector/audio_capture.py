import pyaudio
import numpy as np
import threading
import queue
import time
from .config import Config


class AudioCapture:
    def __init__(self, sample_rate=None, channels=None, chunk_size=None):
        self.sample_rate = sample_rate or Config.SAMPLE_RATE
        self.channels = channels or Config.CHANNELS
        self.chunk_size = chunk_size or Config.CHUNK_SIZE
        self.format = pyaudio.paInt16
        self._pyaudio = None
        self._stream = None
        self._buffer_queue = queue.Queue()
        self._is_running = False
        self._capture_thread = None
        self._device_index = None

    def list_loopback_devices(self):
        p = pyaudio.PyAudio()
        devices = []
        for i in range(p.get_device_count()):
            info = p.get_device_info_by_index(i)
            if info["maxInputChannels"] > 0:
                devices.append({
                    "index": i,
                    "name": info["name"],
                    "channels": info["maxInputChannels"],
                    "sample_rate": int(info["defaultSampleRate"]),
                })
        p.terminate()
        return devices

    def find_loopback_device(self):
        p = pyaudio.PyAudio()
        for i in range(p.get_device_count()):
            info = p.get_device_info_by_index(i)
            name = info["name"].lower()
            if ("loopback" in name or "立体声混音" in name
                    or "stereo mix" in name or "what you hear" in name
                    or "wave out" in name):
                p.terminate()
                return i
        for i in range(p.get_device_count()):
            info = p.get_device_info_by_index(i)
            name = info["name"].lower()
            if ("virtual" in name or "wasapi" in name) and info["maxInputChannels"] > 0:
                p.terminate()
                return i
        p.terminate()
        return pyaudio.paDefaultInputDevice

    def start(self, device_index=None):
        if self._is_running:
            return
        self._device_index = device_index if device_index is not None else self.find_loopback_device()
        self._pyaudio = pyaudio.PyAudio()
        self._stream = self._pyaudio.open(
            format=self.format,
            channels=self.channels,
            rate=self.sample_rate,
            input=True,
            input_device_index=self._device_index,
            frames_per_buffer=self.chunk_size,
        )
        self._is_running = True
        self._capture_thread = threading.Thread(target=self._capture_loop, daemon=True)
        self._capture_thread.start()

    def _capture_loop(self):
        while self._is_running:
            try:
                data = self._stream.read(self.chunk_size, exception_on_overflow=False)
                self._buffer_queue.put(data)
            except OSError:
                break

    def read_audio(self, duration_seconds):
        samples_needed = int(self.sample_rate * duration_seconds)
        frames = []
        collected = 0
        timeout = duration_seconds + 2.0
        start = time.time()

        while collected < samples_needed:
            if time.time() - start > timeout:
                break
            try:
                raw = self._buffer_queue.get(timeout=0.1)
                arr = np.frombuffer(raw, dtype=np.int16)
                if self.channels > 1:
                    arr = arr.reshape(-1, self.channels).mean(axis=1)
                frames.append(arr.astype(np.float32) / 32768.0)
                collected += len(arr)
            except queue.Empty:
                continue

        if not frames:
            return np.zeros(samples_needed, dtype=np.float32)

        audio = np.concatenate(frames)
        if len(audio) >= samples_needed:
            return audio[:samples_needed]
        pad = np.zeros(samples_needed - len(audio), dtype=np.float32)
        return np.concatenate([audio, pad])

    def stop(self):
        self._is_running = False
        if self._capture_thread:
            self._capture_thread.join(timeout=2.0)
        if self._stream:
            try:
                self._stream.stop_stream()
                self._stream.close()
            except Exception:
                pass
            self._stream = None
        if self._pyaudio:
            self._pyaudio.terminate()
            self._pyaudio = None
        with self._buffer_queue.mutex:
            self._buffer_queue.queue.clear()
