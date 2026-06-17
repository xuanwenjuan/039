import psutil
import json


class ProcessCapture:
    @staticmethod
    def snapshot_processes():
        processes = []
        proc_map = {}

        for proc in psutil.process_iter(attrs=[
            "pid", "ppid", "name", "username", "cmdline",
            "cpu_percent", "memory_info", "create_time", "status"
        ]):
            try:
                info = proc.info
                pid = info["pid"]
                mem_rss = info["memory_info"].rss if info.get("memory_info") else 0
                mem_vms = info["memory_info"].vms if info.get("memory_info") else 0
                cmdline = info.get("cmdline") or []
                cmdline_str = " ".join(cmdline) if isinstance(cmdline, list) else str(cmdline)
                record = {
                    "pid": pid,
                    "ppid": info.get("ppid"),
                    "name": info.get("name", ""),
                    "username": info.get("username", ""),
                    "cmdline": cmdline_str,
                    "cpu_percent": info.get("cpu_percent", 0.0) or 0.0,
                    "memory_rss_bytes": mem_rss,
                    "memory_vms_bytes": mem_vms,
                    "create_time": info.get("create_time", 0.0),
                    "status": info.get("status", ""),
                    "children": [],
                }
                processes.append(record)
                proc_map[pid] = record
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue

        roots = []
        for rec in processes:
            ppid = rec.get("ppid")
            if ppid and ppid in proc_map and ppid != rec["pid"]:
                proc_map[ppid]["children"].append(rec)
            else:
                roots.append(rec)

        return roots

    @classmethod
    def snapshot_process_tree_json(cls):
        tree = cls.snapshot_processes()
        return json.dumps(tree, ensure_ascii=False, separators=(",", ":"))

    @staticmethod
    def snapshot_flat_list():
        flat = []
        for proc in psutil.process_iter(attrs=[
            "pid", "ppid", "name", "username", "cmdline",
            "cpu_percent", "memory_info", "status"
        ]):
            try:
                info = proc.info
                mem_rss = info["memory_info"].rss if info.get("memory_info") else 0
                cmdline = info.get("cmdline") or []
                cmdline_str = " ".join(cmdline) if isinstance(cmdline, list) else str(cmdline)
                flat.append({
                    "pid": info["pid"],
                    "ppid": info.get("ppid"),
                    "name": info.get("name", ""),
                    "username": info.get("username", ""),
                    "cmdline": cmdline_str,
                    "cpu_percent": info.get("cpu_percent", 0.0) or 0.0,
                    "memory_rss_mb": round(mem_rss / (1024 * 1024), 2),
                    "status": info.get("status", ""),
                })
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        flat.sort(key=lambda x: x["memory_rss_mb"], reverse=True)
        return flat
