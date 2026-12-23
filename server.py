#!/usr/bin/env python3
"""Lightweight host metrics sampler for the 8se (Xiaomi 8 SE / Debian ARM64).
Reads host /proc and a bind-mounted host /sys, serves JSON + static dashboard.
No third-party dependencies.
"""
import glob
import json
import os
import platform
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(os.environ.get("PORT", "8744"))
SYS = os.environ.get("HOST_SYS", "/host/sys")
APP_DIR = os.path.dirname(os.path.abspath(__file__))
CLK_TCK = float(os.sysconf("SC_CLK_TCK"))
PAGE_SIZE = int(os.sysconf("SC_PAGE_SIZE"))


def rd(path, default=""):
    try:
        with open(path, "r") as f:
            return f.read().strip()
    except Exception:
        return default


def rdi(path, default=0):
    try:
        return int(float(rd(path, str(default))))
    except Exception:
        return default


def rdf(path, default=0.0):
    try:
        return float(rd(path, str(default)))
    except Exception:
        return default


def read_cpu_stat():
    out = {}
    try:
        with open("/proc/stat", "r") as f:
            for line in f:
                if not line.startswith("cpu"):
                    continue
                p = line.split()
                if len(p) < 9:
                    continue
                vals = [int(x) for x in p[1:9]]
                idle = vals[3] + vals[4]
                out[p[0]] = (sum(vals), idle)
    except Exception:
        pass
    return out


class Sampler:
    def __init__(self):
        self.lock = threading.Lock()
        self.snapshot = {}
        self.prev_cpu = {}
        self.prev_net = {}
        self.prev_disk = None
        self.prev_t = None
        self.prev_proc = {}
        self.prev_proc_t = None

    def sample_procs(self):
        """读取 /proc/<pid>/stat：CPU tick 差分得到占用前 5，RSS 得到内存前 5。"""
        now = time.monotonic()
        entries = []
        try:
            pids = os.listdir("/proc")
        except OSError:
            pids = []
        for name in pids:
            if not name.isdigit():
                continue
            pid = int(name)
            if pid <= 0:
                continue
            try:
                with open("/proc/%d/stat" % pid, "rb") as f:
                    data = f.read().decode("utf-8", "replace")
            except OSError:
                continue
            open_paren = data.find("(")
            close_paren = data.rfind(")")
            if open_paren < 0 or close_paren < open_paren:
                continue
            comm = data[open_paren + 1:close_paren]
            rest = data[close_paren + 2:].split()
            if len(rest) < 22 or rest[0] == "Z":
                continue
            try:
                secs = (int(rest[11]) + int(rest[12])) / CLK_TCK
                rss = max(0, int(rest[21])) * PAGE_SIZE
            except (ValueError, IndexError):
                continue
            display = comm.strip() or ("pid %d" % pid)
            entries.append((pid, secs, rss, display))

        top = []
        dtp = (now - self.prev_proc_t) if self.prev_proc_t is not None else 0.0
        if dtp > 0.05:
            for pid, secs, _rss, display in entries:
                old = self.prev_proc.get(pid)
                if old is None:
                    continue
                cpu = max(0.0, (secs - old) / dtp * 100.0)
                if cpu > 0.05:
                    top.append({"pid": pid, "cpu": round(cpu, 1), "name": display[:42]})
            top.sort(key=lambda p: p["cpu"], reverse=True)
        mem_top = [
            {"pid": pid, "name": display[:42], "rss": rss}
            for pid, _secs, rss, display in sorted(entries, key=lambda e: (e[2], e[0]), reverse=True)[:5]
        ]
        self.prev_proc = {pid: secs for pid, secs, _rss, _display in entries}
        self.prev_proc_t = now
        return {"top": top[:5], "mem_top": mem_top}

    def collect(self):
        now = time.monotonic()
        dt = (now - self.prev_t) if self.prev_t else 0.0
        self.prev_t = now

        # ---------------- CPU ----------------
        stat = read_cpu_stat()
        usage = {}
        for name, (total, idle) in stat.items():
            prev = self.prev_cpu.get(name)
            if prev and dt > 0 and total > prev[0]:
                dtotal = total - prev[0]
                didle = idle - prev[1]
                u = 100.0 * (1.0 - didle / dtotal)
            else:
                u = 0.0
            usage[name] = max(0.0, min(100.0, u))
        self.prev_cpu = dict(stat)

        cores = []
        for i in range(64):
            if "cpu%d" % i not in stat:
                break
            freq = rdi("%s/devices/system/cpu/cpu%d/cpufreq/scaling_cur_freq" % (SYS, i), 0)
            online = rd("%s/devices/system/cpu/cpu%d/online" % (SYS, i), "1")
            cores.append({
                "id": i,
                "usage": round(usage.get("cpu%d" % i, 0.0), 1),
                "freq_mhz": int(round(freq / 1000.0)),
                "online": online != "0",
            })

        clusters = []
        for p in sorted(glob.glob("%s/devices/system/cpu/cpufreq/policy*" % SYS)):
            clusters.append({
                "cpus": rd(p + "/related_cpus"),
                "cur_mhz": int(round(rdi(p + "/scaling_cur_freq", 0) / 1000.0)),
                "max_mhz": int(round(rdi(p + "/scaling_max_freq", 0) / 1000.0)),
                "governor": rd(p + "/scaling_governor"),
            })

        # ---------------- Memory ----------------
        mi = {}
        try:
            with open("/proc/meminfo", "r") as f:
                for line in f:
                    k, _, v = line.partition(":")
                    try:
                        mi[k] = int(v.strip().split()[0])
                    except Exception:
                        pass
        except Exception:
            pass
        total = mi.get("MemTotal", 0)
        avail = mi.get("MemAvailable")
        if avail is None:
            avail = mi.get("MemFree", 0) + mi.get("Buffers", 0) + mi.get("Cached", 0)
        used = max(0, total - avail)
        cache = mi.get("Buffers", 0) + mi.get("Cached", 0) + mi.get("SReclaimable", 0) - mi.get("Shmem", 0)
        cache = max(0, cache)
        swap_total = mi.get("SwapTotal", 0)
        swap_used = max(0, swap_total - mi.get("SwapFree", 0))
        memory = {
            "total_kb": total,
            "used_kb": used,
            "avail_kb": avail,
            "cache_kb": cache,
            "used_pct": round(100.0 * used / total, 1) if total else 0.0,
            "swap_total_kb": swap_total,
            "swap_used_kb": swap_used,
            "swap_pct": round(100.0 * swap_used / swap_total, 1) if swap_total else 0.0,
        }

        # ---------------- Temperatures ----------------
        temps = []
        for z in glob.glob("%s/class/thermal/thermal_zone*" % SYS):
            typ = rd(z + "/type")
            raw = rdi(z + "/temp", 0)
            if not typ or raw == 0:
                continue
            temps.append({
                "type": typ,
                "temp": round(raw / 1000.0, 1),
                "id": os.path.basename(z),
            })

        # ---------------- Battery ----------------
        battery = None
        b = "%s/class/power_supply/qcom-battery" % SYS
        if os.path.isdir(b):
            battery = {
                "capacity": rdi(b + "/capacity", -1),
                "status": rd(b + "/status"),
                "temp": round(rdi(b + "/temp", 0) / 10.0, 1),
                "current_ma": round(rdi(b + "/current_now", 0) / 1000.0, 1),
                "voltage_v": round(rdi(b + "/voltage_now", 0) / 1000000.0, 2),
                "start_limit": rdi("%s/class/power_supply/pm660-charger/charge_control_start_threshold" % SYS, 0),
                "end_limit": rdi("%s/class/power_supply/pm660-charger/charge_control_end_threshold" % SYS, 100),
            }

        # ---------------- GPU ----------------
        gpu = None
        for d in sorted(glob.glob("%s/class/devfreq/*" % SYS)):
            nm = rd(d + "/name") or os.path.basename(d)
            if "gpu" not in nm.lower():
                continue
            cur = rdi(d + "/cur_freq", 0)
            mn = rdi(d + "/min_freq", 0)
            mx = rdi(d + "/max_freq", 0)
            act = 0.0
            if mx > mn:
                act = max(0.0, min(100.0, 100.0 * (cur - mn) / (mx - mn)))
            gpu = {
                "name": nm,
                "model": "Adreno 616",
                "cur_mhz": int(round(cur / 1000000.0)),
                "min_mhz": int(round(mn / 1000000.0)),
                "max_mhz": int(round(mx / 1000000.0)),
                "governor": rd(d + "/governor"),
                "activity": round(act, 1),
            }
            break

        # ---------------- Network ----------------
        net = {"iface": "", "rx_bps": 0, "tx_bps": 0, "rx_total": 0, "tx_total": 0}
        try:
            with open("/proc/net/dev", "r") as f:
                lines = f.readlines()[2:]
            cur = {}
            for line in lines:
                name, _, data = line.partition(":")
                name = name.strip()
                if name == "lo" or name.startswith(("docker", "veth", "br-", "sit", "tun", "tap")):
                    continue
                parts = data.split()
                if len(parts) > 8:
                    cur[name] = (int(parts[0]), int(parts[8]))
            route_if = ""
            try:
                with open("/proc/net/route", "r") as f:
                    for line in f.readlines()[1:]:
                        parts = line.split()
                        if len(parts) > 1 and parts[1] == "00000000" and parts[0] in cur:
                            route_if = parts[0]
                            break
            except Exception:
                pass
            primary = "wlan0" if "wlan0" in cur else (route_if or next(iter(cur), ""))
            if primary:
                rx_bps = tx_bps = 0.0
                prev = self.prev_net.get(primary)
                if prev and dt > 0:
                    rx_bps = max(0.0, (cur[primary][0] - prev[0]) / dt)
                    tx_bps = max(0.0, (cur[primary][1] - prev[1]) / dt)
                net = {
                    "iface": primary,
                    "rx_bps": int(round(rx_bps)),
                    "tx_bps": int(round(tx_bps)),
                    "rx_total": cur[primary][0],
                    "tx_total": cur[primary][1],
                }
            self.prev_net = cur
        except Exception:
            pass

        # ---------------- Disk ----------------
        disk = {"total": 0, "used": 0, "free": 0, "pct": 0.0, "read_bps": 0, "write_bps": 0}
        try:
            sec_r = sec_w = 0
            with open("/proc/diskstats", "r") as f:
                for line in f:
                    p = line.split()
                    if len(p) < 10:
                        continue
                    name = p[2]
                    if (name.startswith("mmcblk") and "p" not in name[6:]) or (name.startswith("sd") and len(name) == 3):
                        sec_r += int(p[5])
                        sec_w += int(p[9])
            r_bps = w_bps = 0.0
            if self.prev_disk and dt > 0:
                r_bps = max(0.0, (sec_r - self.prev_disk[0]) * 512.0 / dt)
                w_bps = max(0.0, (sec_w - self.prev_disk[1]) * 512.0 / dt)
            self.prev_disk = (sec_r, sec_w)
            st = os.statvfs("/")
            total_b = st.f_blocks * st.f_frsize
            free_b = st.f_bavail * st.f_frsize
            used_b = total_b - free_b
            disk = {
                "total": int(total_b),
                "used": int(used_b),
                "free": int(free_b),
                "pct": round(100.0 * used_b / total_b, 1) if total_b else 0.0,
                "read_bps": int(round(r_bps)),
                "write_bps": int(round(w_bps)),
            }
        except Exception:
            pass

        # ---------------- System ----------------
        la = rd("/proc/loadavg").split()
        try:
            load = [float(x) for x in la[:3]]
        except Exception:
            load = [0.0, 0.0, 0.0]
        try:
            uptime = float(rd("/proc/uptime", "0 0").split()[0])
        except Exception:
            uptime = 0.0
        model = ""
        try:
            with open("/proc/cpuinfo", "r") as f:
                for line in f:
                    low = line.lower()
                    if low.startswith("hardware") or low.startswith("model name"):
                        model = line.split(":", 1)[1].strip()
                        break
        except Exception:
            pass

        try:
            proc = self.sample_procs()
        except Exception:
            proc = {"top": [], "mem_top": []}

        return {
            "ok": True,
            "ts": int(time.time()),
            "system": {
                "hostname": rd("/proc/sys/kernel/hostname", "unknown"),
                "kernel": platform.release(),
                "arch": platform.machine(),
                "uptime": round(uptime, 1),
                "load": load,
                "cpu_model": model,
            },
            "cpu": {
                "total": round(usage.get("cpu", 0.0), 1),
                "cores": cores,
                "clusters": clusters,
            },
            "memory": memory,
            "temps": temps,
            "battery": battery,
            "gpu": gpu,
            "net": net,
            "disk": disk,
            "proc": proc,
        }

    def run(self):
        while True:
            started = time.monotonic()
            try:
                snap = self.collect()
                with self.lock:
                    self.snapshot = snap
            except Exception as e:
                with self.lock:
                    self.snapshot = {"ok": False, "error": str(e)}
            time.sleep(max(0.3, 2.0 - (time.monotonic() - started)))

    def get(self):
        with self.lock:
            return self.snapshot


SAMPLER = Sampler()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def _send(self, code, body, ctype):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(body)
        except Exception:
            pass

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path == "/" or path == "/index.html":
            try:
                with open(os.path.join(APP_DIR, "index.html"), "rb") as f:
                    self._send(200, f.read(), "text/html; charset=utf-8")
            except Exception:
                self._send(500, "index.html missing", "text/plain; charset=utf-8")
            return
        if path == "/api/stats":
            self._send(200, json.dumps(SAMPLER.get(), ensure_ascii=False), "application/json; charset=utf-8")
            return
        if path == "/favicon.ico":
            self._send(204, b"", "image/x-icon")
            return
        self._send(404, "not found", "text/plain; charset=utf-8")


class DualStackServer(ThreadingHTTPServer):
    address_family = socket.AF_INET6
    daemon_threads = True

    def server_bind(self):
        self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
        super().server_bind()


def main():
    t = threading.Thread(target=SAMPLER.run, daemon=True)
    t.start()
    try:
        srv = DualStackServer(("::", PORT), Handler)
        print("istat-dash listening on [::]:%d (dual-stack IPv4+IPv6, sys=%s)" % (PORT, SYS), flush=True)
    except OSError as e:
        print("dual-stack listen failed (%s), falling back to IPv4" % e, flush=True)
        srv = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
        srv.daemon_threads = True
        print("istat-dash listening on 0.0.0.0:%d (sys=%s)" % (PORT, SYS), flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
