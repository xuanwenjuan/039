import pyaudio
import numpy as np
import threading
import queue
import time
import math
from .config import Config


class AudioCapture:
    def __init__(self, sample_rate=None, channels=None, chunk_size=None):
        self.sample_rate = sample_rate or Config.SAMPLE_RATE
        self.channels = channels or Config.CHANNELS
        self.chunk_size = chunk_size or self._compute_initial_chunk(self.sample_rate)
        self.active_sample_rate = self.sample_rate
        self.active_chunk_size = self.chunk_size
        self.format = pyaudio.paInt16
        self._pyaudio = None
        self._stream = None
        self._buffer_queue = queue.Queue(maxsize=Config.BUFFER_QUEUE_MAXSIZE)
        self._is_running = False
        self._capture_thread = None
        self._device_index = None
        self._switch_lock = threading.Lock()

        self._overflow_count = 0
        self._underflow_count = 0
        self._consecutive_overflows = 0
        self._consecutive_underflows = 0
        self._total_chunks_read = 0
        self._total_silence_frames_inserted = 0
        self._last_adapt_at = 0.0
        self._expected_next_chunk_ts = 0.0
        self._stats_lock = threading.Lock()

    @staticmethod
    def _compute_initial_chunk(sr):
        base = int(round(sr * 0.023))
        base = max(Config.CHUNK_MIN, min(base, Config.CHUNK_MAX))
        return base if base % 16 == 0 else int(math.ceil(base / 16.0)) * 16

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
            with self._stats_lock:
                self._consecutive_overflows = 0
                self._consecutive_underflows = 0
            return True
        except Exception as e:
            print(f"[AudioCapture] 打开流失败 (sr={sample_rate}, chunk={chunk_size}): {e}")
            return False

    def _adapt_chunk_size(self, direction):
        now = time.time()
        if now - self._last_adapt_at < 1.5:
            return False
        self._last_adapt_at = now
        with self._stats_lock:
            cur = self.active_chunk_size
            if direction == "up":
                new = min(cur * 2, Config.CHUNK_MAX)
            else:
                new = max(cur // 2, Config.CHUNK_MIN)
            if new == cur:
                return False
        new = new if new % 16 == 0 else int(math.ceil(new / 16.0)) * 16
        new = max(Config.CHUNK_MIN, min(new, Config.CHUNK_MAX))
        print(f"[AudioCapture] 自适应 chunk: {cur} -> {new} ({direction}, 采样率={self.active_sample_rate}Hz)")
        return self._open_stream(self.active_sample_rate, new)

    def _push_silence_chunk(self, num_samples, sr):
        samples_per_channel = int(num_samples)
        total_samples = samples_per_channel * self.channels
        silent = np.zeros(total_samples, dtype=np.int16).tobytes()
        try:
            self._buffer_queue.put_nowait((silent, sr, False))
            with self._stats_lock:
                self._total_silence_frames_inserted += 1
        except queue.Full:
            pass

    def start(self, device_index=None):
        if self._is_running:
            return
        self._device_index = device_index if device_index is not None else self.find_loopback_device()
        initial_chunk = self._compute_initial_chunk(self.sample_rate)
        if not self._open_stream(self.sample_rate, initial_chunk):
            raise RuntimeError("无法打开音频输入流")
        self._is_running = True
        self._expected_next_chunk_ts = time.time()
        self._capture_thread = threading.Thread(target=self._capture_loop, daemon=True)
        self._capture_thread.start()

    def switch_profile(self, sample_rate, chunk_size):
        with self._switch_lock:
            if not self._is_running:
                return False
            if int(sample_rate) == self.active_sample_rate and int(chunk_size) == self.active_chunk_size:
                return True
            new_chunk = chunk_size or self._compute_initial_chunk(sample_rate)
            return self._open_stream(sample_rate, new_chunk)

    def _capture_loop(self):
        OVERFLOW_ADAPT = Config.OVERFLOW_ADAPT_THRESHOLD
        UNDERFLOW_ADAPT = Config.UNDERFLOW_ADAPT_THRESHOLD
        BYTES_PER_SAMPLE = 2
        while self._is_running:
            try:
                cs = self.active_chunk_size
                sr = self.active_sample_rate
                if self._stream and cs > 0:
                    expected_bytes = cs * self.channels * BYTES_PER_SAMPLE
                    data = None
                    overflowed = False
                    try:
                        data = self._stream.read(cs, exception_on_overflow=True)
                    except OSError as e:
                        msg = str(e).lower()
                        if "overflow" in msg or "overrun" in msg or isinstance(e, (IOError, OSError)):
                            overflowed = True
                            data = None
                        else:
                            raise

                    if overflowed or (data is not None and len(data) < expected_bytes):
                        if not overflowed:
                            overflowed = True
                        with self._stats_lock:
                            self._overflow_count += 1
                            self._consecutive_overflows += 1
                            self._consecutive_underflows = 0
                        if self._consecutive_overflows >= OVERFLOW_ADAPT and self._adapt_chunk_size("up"):
                            self._consecutive_overflows = 0
                        if Config.SILENCE_PAD_ON_UNDERRUN:
                            self._push_silence_chunk(cs, sr)
                        continue

                    if data is None:
                        if Config.SILENCE_PAD_ON_UNDERRUN:
                            self._push_silence_chunk(cs, sr)
                        time.sleep(0.005)
                        continue

                    try:
                        self._buffer_queue.put((data, sr, True), timeout=0.2)
                        enqueued = True
                    except queue.Full:
                        enqueued = False
                        with self._stats_lock:
                            self._overflow_count += 1
                            self._consecutive_overflows += 1
                            self._consecutive_underflows = 0
                        if Config.SILENCE_PAD_ON_UNDERRUN:
                            pass
                        if self._consecutive_overflows >= OVERFLOW_ADAPT and self._adapt_chunk_size("up"):
                            self._consecutive_overflows = 0
                        continue

                    with self._stats_lock:
                        self._total_chunks_read += 1
                        if enqueued:
                            self._consecutive_underflows += 1
                            self._consecutive_overflows = 0
                    if (enqueued and self._consecutive_underflows >= UNDERFLOW_ADAPT
                            and self._buffer_queue.qsize() < 2
                            and self._adapt_chunk_size("down")):
                        self._consecutive_underflows = 0
                else:
                    time.sleep(0.01)
            except OSError:
                break
            except Exception:
                time.sleep(0.05)

    def get_stats(self):
        with self._stats_lock:
            return {
                "overflow_count": self._overflow_count,
                "underflow_count": self._underflow_count,
                "silence_inserted": self._total_silence_frames_inserted,
                "total_chunks": self._total_chunks_read,
                "active_sample_rate": self.active_sample_rate,
                "active_chunk_size": self.active_chunk_size,
            }

    def read_audio(self, duration_seconds, target_sample_rate=None):
        target_sr = int(target_sample_rate or self.sample_rate)
        frames = []
        collected = 0
        samples_needed = int(target_sr * duration_seconds)
        timeout = duration_seconds + 3.0
        start = time.time()
        last_data_ts = time.time()

        while collected < samples_needed:
            now = time.time()
            if now - start > timeout:
                remaining = samples_needed - collected
                if remaining > 0 and Config.SILENCE_PAD_ON_UNDERRUN:
                    frames.append(np.zeros(remaining, dtype=np.float32))
                break

            try:
                item = self._buffer_queue.get(timeout=0.1)
                if len(item) == 3:
                    raw, orig_sr, is_real = item
                else:
                    raw, orig_sr = item
                    is_real = True
                last_data_ts = now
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
                elapsed_silent = now - last_data_ts
                if elapsed_silent > 0.3 and Config.SILENCE_PAD_ON_UNDERRUN and collected < samples_needed:
                    gap_samples = int(target_sr * 0.05)
                    if gap_samples > 0:
                        frames.append(np.zeros(gap_samples, dtype=np.float32))
                    collected += gap_samples
                    last_data_ts = now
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
