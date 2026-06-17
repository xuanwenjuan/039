import subprocess
import json
import sys
import os
import re
from collections import defaultdict

SUSPICIOUS_PORTS = {
    4444: "Metasploit",
    5555: "Metasploit",
    8080: "HTTP Proxy / Ransomware C2",
    8443: "Reverse HTTPS",
    9001: "TOR Relay",
    9050: "TOR SOCKS",
    9051: "TOR Control",
    3389: "RDP (Possible Brute-force)",
    5985: "WinRM",
    5986: "WinRM HTTPS",
    135: "WMI/RPC",
    445: "SMB (Ransomware Propagation)",
    139: "NetBIOS",
}

SUSPICIOUS_PROCESS_KEYWORDS = [
    "tor", "ransom", "crypt", "encrypt", "decrypt", "mimikatz",
    "cobalt", "strike", "meterpreter", "reverse", "shell",
    "powershell", "cmd.exe", "nc.exe", "netcat", "wget", "curl",
    "psexec", "wmiprvse", "mshta", "cscript", "wscript",
]


class NetworkCapture:
    @staticmethod
    def _run_netstat():
        try:
            if sys.platform.startswith("win"):
                result = subprocess.run(
                    ["netstat", "-ano"],
                    capture_output=True,
                    text=True,
                    timeout=8,
                    creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0,
                )
            else:
                result = subprocess.run(
                    ["netstat", "-anp"],
                    capture_output=True,
                    text=True,
                    timeout=8,
                )
            return result.stdout
        except Exception:
            return ""

    @staticmethod
    def _parse_netstat(output):
        connections = []
        lines = output.strip().splitlines()
        header_seen = False

        for line in lines:
            line = line.strip()
            if not line:
                continue
            if line.startswith(("Active", "Proto", "协议")):
                header_seen = True
                continue
            if not header_seen:
                continue

            parts = re.split(r"\s+", line)
            if len(parts) < 4:
                continue

            proto = parts[0]
            if proto not in ("TCP", "UDP", "tcp", "udp"):
                continue

            if sys.platform.startswith("win") and len(parts) >= 5:
                local = parts[1]
                remote = parts[2]
                state = parts[3] if len(parts) > 3 else ""
                pid = parts[-1]
            elif not sys.platform.startswith("win") and len(parts) >= 6:
                local = parts[3]
                remote = parts[4]
                state = parts[5] if len(parts) > 5 else ""
                pid_prog = parts[-1]
                m = re.match(r"(\d+)/", pid_prog)
                pid = m.group(1) if m else ""
            else:
                continue

            try:
                pid_int = int(pid) if pid.isdigit() else None
            except Exception:
                pid_int = None

            local_port = None
            remote_port = None
            local_ip = local
            remote_ip = remote
            if ":" in local:
                local_port_str = local.rsplit(":", 1)[-1]
                local_ip = local.rsplit(":", 1)[0]
                if local_port_str.isdigit():
                    local_port = int(local_port_str)
            if ":" in remote:
                remote_port_str = remote.rsplit(":", 1)[-1]
                remote_ip = remote.rsplit(":", 1)[0]
                if remote_port_str.isdigit():
                    remote_port = int(remote_port_str)

            is_outbound = (
                remote_port is not None
                and remote_ip not in ("0.0.0.0", "::", "[::]", "127.0.0.1", "::1", "[::1]")
                and state not in ("LISTENING", "LISTEN")
            )

            connections.append({
                "proto": proto.upper(),
                "local": local,
                "remote": remote,
                "local_ip": local_ip,
                "remote_ip": remote_ip,
                "local_port": local_port,
                "remote_port": remote_port,
                "state": state,
                "pid": pid_int,
                "is_outbound": is_outbound,
            })
        return connections

    @staticmethod
    def _get_process_name(pid):
        if not pid:
            return ""
        try:
            import psutil
            proc = psutil.Process(pid)
            return proc.name()
        except Exception:
            return ""

    @staticmethod
    def _score_connection(conn):
        score = 0
        reasons = []
        proc_name = NetworkCapture._get_process_name(conn["pid"]).lower()

        if conn["remote_port"] in SUSPICIOUS_PORTS:
            score += 3
            reasons.append(f"可疑端口 {conn['remote_port']} ({SUSPICIOUS_PORTS[conn['remote_port']]})")

        for kw in SUSPICIOUS_PROCESS_KEYWORDS:
            if kw in proc_name:
                score += 2
                reasons.append(f"可疑进程名 '{kw}'")
                break

        if conn["proto"] == "TCP" and conn["remote_port"] and conn["remote_port"] > 1024:
            if conn["state"] in ("ESTABLISHED", "SYN_SENT"):
                if conn["is_outbound"] and conn["remote_ip"].count(".") == 3:
                    octets = conn["remote_ip"].split(".")
                    if octets[0] in ("3", "13", "18", "34", "35", "52", "54", "104", "140", "185", "199"):
                        pass

        if conn["remote_ip"] in ("0.0.0.0", "127.0.0.1", "::1") or not conn["remote_port"]:
            score = 0

        return score, reasons, proc_name

    @classmethod
    def get_suspicious_connections(cls, min_score=3, limit=30):
        output = cls._run_netstat()
        connections = cls._parse_netstat(output)
        scored = []

        for conn in connections:
            score, reasons, proc_name = cls._score_connection(conn)
            if score >= min_score and conn["is_outbound"]:
                scored.append({
                    **conn,
                    "process_name": proc_name,
                    "score": score,
                    "reasons": reasons,
                })

        scored.sort(key=lambda x: x["score"], reverse=True)
        return scored[:limit]

    @classmethod
    def snapshot_network_json(cls, min_score=3):
        conns = cls.get_suspicious_connections(min_score=min_score)
        return json.dumps(conns, ensure_ascii=False, separators=(",", ":"))

    @classmethod
    def summary(cls, min_score=3):
        conns = cls.get_suspicious_connections(min_score=min_score)
        by_proc = defaultdict(list)
        for c in conns:
            key = c.get("process_name") or f"PID:{c['pid']}"
            by_proc[key].append(c)
        lines = []
        for proc, items in list(by_proc.items())[:10]:
            for c in items[:3]:
                reasons = "; ".join(c.get("reasons", [])) or "未知"
                lines.append(
                    f"    - PID={c.get('pid', '-'):>6} {proc:25s} -> {c.get('remote', '-'):35s} "
                    f"score={c.get('score', 0)} 原因: {reasons}"
                )
        return lines, len(conns)
