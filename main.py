#!/usr/bin/env python3
import argparse
import sys
import time
import signal
import logging
from datetime import datetime

from detector.config import Config
from detector.audio_capture import AudioCapture
from detector.spectrum_analyzer import SpectrumAnalyzer
from detector.baseline import BaselineManager
from detector.anomaly_detector import AnomalyDetector
from detector.process_capture import ProcessCapture
from detector.database import AlertDatabase
from detector.fingerprint import FingerprintClassifier
from detector.idle_monitor import IdleMonitor
from detector.jsonl_logger import JsonlLogger

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("acoustic-detector")


class DetectorCLI:
    def __init__(self):
        self.audio = None
        self.analyzer = SpectrumAnalyzer()
        self.baseline = BaselineManager()
        self.anomaly = AnomalyDetector()
        self.db = AlertDatabase()
        self.fingerprint = FingerprintClassifier()
        self.idle = IdleMonitor()
        self.jsonl = JsonlLogger()
        self._running = False
        self._last_alert_at = 0
        self._alert_cooldown = 10.0
        self._prev_idle_state = IdleMonitor.STATE_ACTIVE

    def _setup_signal_handlers(self):
        def handler(sig, frame):
            logger.info("收到停止信号，正在退出...")
            self._running = False
        signal.signal(signal.SIGINT, handler)
        signal.signal(signal.SIGTERM, handler)

    def cmd_list_devices(self, args):
        logger.info("正在枚举可用的音频输入设备（寻找Loopback / 立体声混音设备）:")
        devices = self.audio.list_loopback_devices() if self.audio else AudioCapture().list_loopback_devices()
        if not devices:
            logger.warning("未找到可用的音频输入设备。请检查系统是否启用立体声混音或虚拟音频设备。")
            return 1
        for d in devices:
            print(f"  [{d['index']}] {d['name']} (通道={d['channels']}, 采样率={d['sample_rate']})")
        return 0

    def _handle_idle_transition(self, idle_info):
        cur = idle_info["state"]
        if cur == self._prev_idle_state:
            return
        prev = self._prev_idle_state
        self._prev_idle_state = cur
        if cur == IdleMonitor.STATE_IDLE:
            logger.info(
                f"💤 检测到系统空闲（CPU={idle_info['cpu_percent']}%, "
                f"磁盘={idle_info['disk_kbps']}KB/s 已持续>={idle_info['trigger_seconds']}s），"
                f"进入休眠模式：降采样至 {Config.SAMPLE_RATE_IDLE}Hz 并暂停分析"
            )
            self.jsonl.log(
                "idle_enter",
                cpu_percent=idle_info["cpu_percent"],
                disk_kbps=idle_info["disk_kbps"],
                idle_seconds=idle_info["idle_seconds"],
                sample_rate=Config.SAMPLE_RATE_IDLE,
            )
            self.audio.switch_profile(Config.SAMPLE_RATE_IDLE, Config.CHUNK_SIZE_IDLE)
        else:
            logger.info(
                f"▶ 检测到系统活动恢复（CPU={idle_info['cpu_percent']}%, "
                f"磁盘={idle_info['disk_kbps']}KB/s），退出休眠模式，恢复全采样率检测"
            )
            self.jsonl.log(
                "idle_exit",
                cpu_percent=idle_info["cpu_percent"],
                disk_kbps=idle_info["disk_kbps"],
                sample_rate=Config.SAMPLE_RATE,
            )
            self.audio.switch_profile(Config.SAMPLE_RATE, Config.CHUNK_SIZE)

    def cmd_run(self, args):
        Config.ensure_dirs()
        self.audio = AudioCapture()
        self._setup_signal_handlers()

        threshold = args.threshold if args.threshold is not None else Config.SIMILARITY_THRESHOLD
        baseline_sec = args.baseline if args.baseline else Config.BASELINE_DURATION
        disable_idle = getattr(args, "no_idle", False)
        self.anomaly.threshold = threshold
        self.baseline.baseline_duration = baseline_sec

        device_index = args.device
        logger.info(
            f"启动检测器: 阈值={threshold}, 基线学习时长={baseline_sec}s, "
            f"窗口={Config.WINDOW_SECONDS}s, 步长={Config.STEP_SECONDS}s, "
            f"智能休眠={'禁用' if disable_idle else '启用'}"
        )
        logger.info(f"数据库路径: {Config.DB_PATH}")
        logger.info(f"JSONL 日志路径: {Config.LOG_PATH}")
        self.jsonl.log(
            "detector_start",
            threshold=threshold,
            baseline_seconds=baseline_sec,
            sample_rate=Config.SAMPLE_RATE,
            idle_enabled=not disable_idle,
        )

        try:
            self.audio.start(device_index=device_index)
        except Exception as e:
            logger.error(f"启动音频采集失败: {e}")
            logger.info("尝试使用 '--list-devices' 查看可用设备，并用 '--device <索引>' 指定。")
            self.jsonl.log("detector_error", error=str(e), stage="audio_start")
            return 2

        logger.info("音频采集已启动，开始学习基线噪声谱（请勿播放任何音频）...")
        self._running = True

        step_sec = Config.STEP_SECONDS
        next_read_at = time.time()
        next_idle_check_at = time.time()

        try:
            while self._running:
                now = time.time()
                sleep_for = next_read_at - now
                if sleep_for > 0:
                    time.sleep(sleep_for)
                next_read_at += step_sec

                idle_info = None
                if not disable_idle and now >= next_idle_check_at:
                    idle_info = self.idle.sample()
                    next_idle_check_at = now + 2.0
                    self._handle_idle_transition(idle_info)

                if not disable_idle and self.idle.is_idle:
                    if idle_info is None:
                        idle_info = self.idle.sample()
                    self.db.insert_metric(
                        1.0,
                        is_idle=True,
                        cpu_percent=idle_info["cpu_percent"],
                        disk_kbps=idle_info["disk_kbps"],
                        state=idle_info["state"],
                    )
                    continue

                audio_window = self.audio.read_audio(
                    Config.WINDOW_SECONDS, target_sample_rate=Config.SAMPLE_RATE
                )
                spectrum = self.analyzer.compute_spectrum_vector(audio_window)

                if not self.baseline.is_ready:
                    self.baseline.add_spectrum(spectrum)
                    progress = int(self.baseline.progress * 100)
                    sys.stdout.write(f"\r  基线学习进度: {progress:3d}%   ")
                    sys.stdout.flush()
                    if self.baseline.is_ready:
                        sys.stdout.write("\n")
                        logger.info("基线学习完成，开始实时异常检测...")
                        self.jsonl.log("baseline_ready", baseline_seconds=baseline_sec)
                        self.db.insert_metric(1.0, is_baseline_period=True)
                    continue

                similarity = self.baseline.similarity(spectrum)
                is_anomaly = self.anomaly.check(similarity)

                if idle_info is None:
                    idle_info = self.idle.sample()
                self.db.insert_metric(
                    similarity,
                    is_anomaly=is_anomaly,
                    is_idle=idle_info.get("state") == IdleMonitor.STATE_IDLE,
                    cpu_percent=idle_info.get("cpu_percent"),
                    disk_kbps=idle_info.get("disk_kbps"),
                    state=idle_info.get("state"),
                )

                status_color = ""
                status_label = "OK  "
                if is_anomaly:
                    status_color = "\033[91m"
                    status_label = "WARN"
                reset = "\033[0m"
                ts = datetime.now().strftime("%H:%M:%S")
                idle_tag = f" [{idle_info.get('state')}]" if idle_info else ""
                print(
                    f"[{ts}] 相似度={similarity:.4f} 阈值={threshold} "
                    f"状态={status_color}{status_label}{reset}{idle_tag}"
                )

                if is_anomaly:
                    self._trigger_alert(similarity, threshold, audio_window)

        finally:
            logger.info("正在停止音频采集...")
            self.audio.stop()
            self.db.close()
            self.jsonl.log("detector_stop")
            self.jsonl.close()
            logger.info("检测器已停止。")
        return 0

    def _trigger_alert(self, similarity, threshold, audio_window):
        now = time.time()
        if now - self._last_alert_at < self._alert_cooldown:
            return
        self._last_alert_at = now

        logger.warning(f"\n{'='*60}")
        logger.warning(f" ⚠ 检测到异常数据外泄信号！相似度={similarity:.4f}")

        classification = self.fingerprint.classify(audio_window)
        logger.warning(
            f" 指纹分类: [{classification['category_key']}] "
            f"{classification['category_label']}"
        )
        for band_name, band_info in classification["bands"].items():
            flag = "✓" if band_info["triggered"] else " "
            logger.warning(
                f"    {flag} {band_name}  "
                f"{band_info['low_hz']:.0f}-{band_info['high_hz']:.0f}Hz  "
                f"SNR={band_info['snr_db']:+.2f}dB  "
                f"(阈值≥+{classification['snr_threshold_db']}dB)"
            )
        logger.warning(f" 正在捕获系统进程列表...")

        try:
            process_tree_json = ProcessCapture.snapshot_process_tree_json()
            flat_list = ProcessCapture.snapshot_flat_list()
            process_count = len(flat_list)
        except Exception as e:
            logger.error(f"捕获进程列表失败: {e}")
            process_tree_json = "[]"
            process_count = 0

        alert_id = self.db.insert_alert(
            similarity=similarity,
            threshold=threshold,
            recent_similarities=self.anomaly.recent_similarities,
            process_tree_json=process_tree_json,
            process_count=process_count,
            category_key=classification["category_key"],
            category_label=classification["category_label"],
            fingerprint_json=classification,
        )
        logger.warning(
            f" 告警已写入数据库 (Alert ID={alert_id}, "
            f"分类={classification['category_label']}, 进程数={process_count})"
        )

        self.jsonl.log(
            "alert",
            alert_id=alert_id,
            similarity=round(float(similarity), 6),
            threshold=float(threshold),
            recent_similarities=[round(float(s), 6) for s in self.anomaly.recent_similarities],
            category_key=classification["category_key"],
            category_label=classification["category_label"],
            fingerprint=classification,
            process_count=process_count,
        )

        logger.warning(f"  内存占用 Top 5 进程:")
        for proc in flat_list[:5]:
            logger.warning(
                f"    - PID={proc['pid']:6d} {proc['name']:25s} "
                f"RSS={proc['memory_rss_mb']:.1f}MB  CPU={proc['cpu_percent']:.1f}%"
            )
            if proc["cmdline"]:
                logger.warning(f"      Cmd: {proc['cmdline'][:120]}")
        logger.warning(f"{'='*60}\n")
        self.anomaly.reset()

    def cmd_alerts(self, args):
        limit = args.limit or 50
        category = getattr(args, "category", None)
        alerts = self.db.query_alerts(limit=limit, category=category)
        if not alerts:
            logger.info("暂无告警记录。")
            return 0
        logger.info(f"最近 {len(alerts)} 条告警:")
        header = (
            f"{'ID':>5}  {'时间':<19}  {'相似度':>8}  {'阈值':>8}  "
            f"{'分类':<16}  {'进程数':>6}  {'ACK':>4}"
        )
        print(header)
        print("-" * len(header))
        for a in alerts:
            ack = "✓" if a["acknowledged"] else "-"
            cat = a.get("category_label") or a.get("category_key") or "-"
            print(
                f"{a['id']:>5}  {a['timestamp']:<19}  {a['similarity']:>8.4f}  "
                f"{a['threshold']:>8.4f}  {cat:<16}  {a['process_count']:>6}  {ack:>4}"
            )
        return 0

    def cmd_ack(self, args):
        if args.all:
            alerts = self.db.query_alerts(limit=10000, acknowledged=False)
            count = 0
            for a in alerts:
                if self.db.acknowledge_alert(a["id"]):
                    count += 1
            logger.info(f"已确认 {count} 条告警。")
            self.jsonl.log("alerts_ack_all", count=count)
            return 0
        if not args.id:
            logger.error("请指定告警 ID 或使用 --all")
            return 1
        ok = self.db.acknowledge_alert(args.id)
        if ok:
            logger.info(f"告警 #{args.id} 已确认。")
            self.jsonl.log("alert_ack", alert_id=args.id)
            return 0
        logger.error(f"未找到告警 #{args.id}。")
        return 1

    def cmd_stats(self, args):
        total = self.db.get_alerts_count()
        unack = self.db.get_alerts_count(acknowledged=False)
        cat_counts = self.db.get_category_counts()
        metrics = self.db.query_metrics(limit=5000)
        if metrics:
            sims = [
                m["similarity"]
                for m in metrics
                if not m.get("is_baseline_period") and not m.get("is_idle")
            ]
            if sims:
                avg_sim = sum(sims) / len(sims)
                min_sim = min(sims)
                logger.info(
                    f"相似度统计 (最近 {len(sims)} 个采样): 平均={avg_sim:.4f}, 最低={min_sim:.4f}"
                )
            idle_count = sum(1 for m in metrics if m.get("is_idle"))
            if idle_count:
                logger.info(f"休眠样本数: {idle_count}/{len(metrics)}")
        logger.info(f"告警总数: {total}, 未确认: {unack}")
        if cat_counts:
            logger.info("按分类统计:")
            for k, v in cat_counts.items():
                label = Config.ALERT_CATEGORIES.get(k, k)
                logger.info(f"  - {k} ({label}): {v}")
        logger.info(f"数据库路径: {Config.DB_PATH}")
        logger.info(f"JSONL 日志路径: {Config.LOG_PATH}")
        return 0

    def build_parser(self):
        parser = argparse.ArgumentParser(
            prog="acoustic-detector",
            description="基于音频侧信道分析的勒索软件数据外泄检测工具",
        )
        sub = parser.add_subparsers(dest="command", required=True)

        p_run = sub.add_parser("run", help="启动实时检测")
        p_run.add_argument("--device", type=int, default=None,
                           help="指定音频输入设备索引 (使用 list-devices 查看)")
        p_run.add_argument("--threshold", type=float, default=None,
                           help=f"相似度阈值 (默认 {Config.SIMILARITY_THRESHOLD})")
        p_run.add_argument("--baseline", type=int, default=0,
                           help=f"基线学习时长（秒，默认 {Config.BASELINE_DURATION}）")
        p_run.add_argument("--no-idle", action="store_true",
                           help="禁用智能休眠模式")

        sub.add_parser("list-devices", help="列出可用的音频输入设备")

        p_alerts = sub.add_parser("alerts", help="查询告警历史")
        p_alerts.add_argument("--limit", type=int, default=50, help="查询条数 (默认50)")
        p_alerts.add_argument("--category", type=str, default=None,
                              choices=list(Config.ALERT_CATEGORIES.keys()),
                              help="按分类过滤 (ransomware / bulk_read / unknown)")

        p_ack = sub.add_parser("ack", help="确认告警")
        p_ack.add_argument("--id", type=int, default=None, help="告警ID")
        p_ack.add_argument("--all", action="store_true", help="确认所有未处理告警")

        sub.add_parser("stats", help="显示统计信息")
        return parser

    def main(self, argv=None):
        parser = self.build_parser()
        args = parser.parse_args(argv)
        command = args.command

        if command == "list-devices":
            return self.cmd_list_devices(args)
        if command == "run":
            return self.cmd_run(args)
        if command == "alerts":
            return self.cmd_alerts(args)
        if command == "ack":
            return self.cmd_ack(args)
        if command == "stats":
            return self.cmd_stats(args)
        parser.print_help()
        return 1


def main():
    cli = DetectorCLI()
    sys.exit(cli.main())


if __name__ == "__main__":
    main()
