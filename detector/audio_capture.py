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
        self.active_sample_rate = self.sample_rate
        self.active_chunk_size = self.chunk_size
        self.format = pyaudio.paInt16
        self._pyaudio = None
        self._stream = None
        self._buffer_queue = queue.Queue()
        self._is_running = False
        self._capture_thread = None
        self._device_index = None
        self._switch_lock = threading.Lock()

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

    def _open_stream(self, sample_rate, chunk_size):
        if self._pyaudio is None:
            self._pyaudio = pyaudio.PyAudio()
        try:
            if self._stream:
                try:
                    self._stream.stop_stream()
                    self._stream.close()
                except Exception:
                    pass
                self._stream = None
            with self._buffer_queue.mutex:
                self._buffer_queue.queue.clear()
            self._stream = self._pyaudio.open(
                format=self.format,
                channels=self.channels,
                rate=int(sample_rate),
                input=True,
                input_device_index=self._device_index,
                frames_per_buffer=int(chunk_size),
            )
            self.active_sample_rate = int(sample_rate)
            self.active_chunk_size = int(chunk_size)
            return True
        except Exception as e:
            print(f"[AudioCapture] 打开流失败 (sr={sample_rate}): {e}")
            return False

    def start(self, device_index=None):
        if self._is_running:
            return
        self._device_index = device_index if device_index is not None else self.find_loopback_device()
        if not self._open_stream(self.sample_rate, self.chunk_size):
            raise RuntimeError("无法打开音频输入流")
        self._is_running = True
        self._capture_thread = threading.Thread(target=self._capture_loop, daemon=True)
        self._capture_thread.start()

    def switch_profile(self, sample_rate, chunk_size):
        with self._switch_lock:
            if not self._is_running:
                return False
            if int(sample_rate) == self.active_sample_rate and int(chunk_size) == self.active_chunk_size:
                return True
            return self._open_stream(sample_rate, chunk_size)

    def _capture_loop(self):
        while self._is_running:
            try:
                cs = self.active_chunk_size
                if self._stream and cs > 0:
                    data = self._stream.read(cs, exception_on_overflow=False)
                    self._buffer_queue.put((data, self.active_sample_rate))
                else:
                    time.sleep(0.01)
            except OSError:
                break
            except Exception:
                time.sleep(0.05)

    def read_audio(self, duration_seconds, target_sample_rate=None):
        target_sr = int(target_sample_rate or self.sample_rate)
        frames = []
        collected = 0
        samples_needed = int(target_sr * duration_seconds)
        timeout = duration_seconds + 3.0
        start = time.time()

        while collected < samples_needed:
            if time.time() - start > timeout:
                break
            try:
                raw, orig_sr = self._buffer_queue.get(timeout=0.1)
                arr = np.frombuffer(raw, dtype=np.int16)
                if self.channels > 1:
                    arr = arr.reshape(-1, self.channels).mean(axis=1)
                mono = arr.astype(np.float32) / 32768.0
                if orig_sr != target_sr and orig_sr > 0:
                    try:
                        import librosa
                        mono = librosa.resample(mono, orig_sr=orig_sr, target_sr=target_sr)
                    except Exception:
                        ratio = target_sr / orig_sr
                        n_out = int(len(mono) * ratio)
                        if n_out > 0:
                            idx = (np.arange(n_out) * orig_sr / target_sr).astype(int)
                            idx = np.clip(idx, 0, len(mono) - 1)
                            mono = mono[idx]
                frames.append(mono)
                collected += len(mono)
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
