import ctypes
from ctypes import wintypes
import hmac
import os
import platform
import re
import secrets
import subprocess
import threading
import time
from flask import Flask, jsonify, render_template, request, session
import psutil

app = Flask(__name__)
app.secret_key = os.environ.get("DASHBOARD_SECRET") or secrets.token_hex(32)
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"

# Wajib ganti PIN default ini (atau set environment variable DASHBOARD_PIN)
CONTROL_PIN = os.environ.get("DASHBOARD_PIN", "1234")
UNLOCK_TTL_SECONDS = 900  # 15 menit
MAX_FAILED_ATTEMPTS = 5
LOCKOUT_SECONDS = 60

IS_WINDOWS = platform.system() == "Windows"
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if IS_WINDOWS else 0

# Virtual-Key Codes Windows untuk Volume & Media
VK_VOLUME_MUTE = 0xAD
VK_VOLUME_DOWN = 0xAE
VK_VOLUME_UP = 0xAF
VK_MEDIA_NEXT_TRACK = 0xB0
VK_MEDIA_PREV_TRACK = 0xB1
VK_MEDIA_PLAY_PAUSE = 0xB3

KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002

if IS_WINDOWS:
    user32 = ctypes.windll.user32
    powrprof = ctypes.windll.powrprof
    powrprof.SetSuspendState.argtypes = [ctypes.c_bool, ctypes.c_bool, ctypes.c_bool]
    powrprof.SetSuspendState.restype = ctypes.c_bool


# Pembaca beban GPU bawaan Windows via PDH (mendukung Intel UHD/Iris & AMD Radeon)
class PDH_FMT_COUNTERVALUE_UNION(ctypes.Union):
    _fields_ = [
        ("longValue", ctypes.c_long),
        ("doubleValue", ctypes.c_double),
        ("largeValue", ctypes.c_longlong),
        ("AnsiStringValue", ctypes.c_char_p),
        ("WideStringValue", ctypes.c_wchar_p),
    ]


class PDH_FMT_COUNTERVALUE(ctypes.Structure):
    _fields_ = [
        ("CStatus", wintypes.DWORD),
        ("value", PDH_FMT_COUNTERVALUE_UNION),
    ]


class PDH_FMT_COUNTERVALUE_ITEM_W(ctypes.Structure):
    _fields_ = [
        ("szName", wintypes.LPWSTR),
        ("FmtValue", PDH_FMT_COUNTERVALUE),
    ]


class WindowsGpuMonitor:
    PDH_FMT_DOUBLE = 0x00000200
    PDH_MORE_DATA = 0x800007D2
    PDH_NO_DATA = 0x800007D5
    ENG_RE = re.compile(r"engtype_([A-Za-z0-9_]+)", re.IGNORECASE)

    def __init__(self):
        self.supported = False
        self.pdh = None
        self.query = wintypes.HANDLE()
        self.counter = wintypes.HANDLE()
        if not IS_WINDOWS:
            return
        try:
            self.pdh = ctypes.windll.pdh
            self.pdh.PdhOpenQueryW.argtypes = [
                wintypes.LPCWSTR,
                ctypes.c_size_t,
                ctypes.POINTER(wintypes.HANDLE),
            ]
            self.pdh.PdhOpenQueryW.restype = wintypes.DWORD

            self.pdh.PdhAddEnglishCounterW.argtypes = [
                wintypes.HANDLE,
                wintypes.LPCWSTR,
                ctypes.c_size_t,
                ctypes.POINTER(wintypes.HANDLE),
            ]
            self.pdh.PdhAddEnglishCounterW.restype = wintypes.DWORD

            self.pdh.PdhCollectQueryData.argtypes = [wintypes.HANDLE]
            self.pdh.PdhCollectQueryData.restype = wintypes.DWORD

            self.pdh.PdhGetFormattedCounterArrayW.argtypes = [
                wintypes.HANDLE,
                wintypes.DWORD,
                ctypes.POINTER(wintypes.DWORD),
                ctypes.POINTER(wintypes.DWORD),
                ctypes.POINTER(PDH_FMT_COUNTERVALUE_ITEM_W),
            ]
            self.pdh.PdhGetFormattedCounterArrayW.restype = wintypes.DWORD

            if self.pdh.PdhOpenQueryW(None, 0, ctypes.byref(self.query)) != 0:
                return
            status = self.pdh.PdhAddEnglishCounterW(
                self.query,
                r"\GPU Engine(*)\Utilization Percentage",
                0,
                ctypes.byref(self.counter),
            )
            if status != 0:
                return
            self.pdh.PdhCollectQueryData(self.query)
            self.supported = True
        except Exception:
            self.supported = False

    def read_load(self):
        if not self.supported:
            return None
        try:
            if self.pdh.PdhCollectQueryData(self.query) != 0:
                return None
            buf_size = wintypes.DWORD(0)
            item_count = wintypes.DWORD(0)
            status = self.pdh.PdhGetFormattedCounterArrayW(
                self.counter,
                self.PDH_FMT_DOUBLE,
                ctypes.byref(buf_size),
                ctypes.byref(item_count),
                None,
            )
            if status == self.PDH_NO_DATA:
                return 0.0
            if status != self.PDH_MORE_DATA or buf_size.value == 0:
                return None

            raw_buf = ctypes.create_string_buffer(buf_size.value)
            items_ptr = ctypes.cast(raw_buf, ctypes.POINTER(PDH_FMT_COUNTERVALUE_ITEM_W))
            status = self.pdh.PdhGetFormattedCounterArrayW(
                self.counter,
                self.PDH_FMT_DOUBLE,
                ctypes.byref(buf_size),
                ctypes.byref(item_count),
                items_ptr,
            )
            if status != 0:
                return None

            engine_totals = {}
            for i in range(item_count.value):
                item = items_ptr[i]
                if item.FmtValue.CStatus not in (0, 1):
                    continue
                val = item.FmtValue.value.doubleValue
                if val <= 0:
                    continue
                name = item.szName or ""
                m = self.ENG_RE.search(name)
                eng = m.group(1).lower() if m else "3d"
                engine_totals[eng] = engine_totals.get(eng, 0.0) + val

            if not engine_totals:
                return 0.0
            peak = min(max(engine_totals.values()), 100.0)
            return round(peak, 1)
        except Exception:
            return None


latest_stats = {}
stats_lock = threading.Lock()
latest_cpu_temp = None
temp_lock = threading.Lock()
gpu_name_cached = None
failed_attempts = {}
auth_lock = threading.Lock()


def format_uptime(seconds):
    seconds = int(seconds)
    days, rem = divmod(seconds, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, _ = divmod(rem, 60)
    if days > 0:
        return f"{days}h {hours}j {minutes}m"
    return f"{hours}j {minutes}m"


def detect_windows_gpu_name():
    if not IS_WINDOWS:
        return None
    try:
        proc = subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                "Get-CimInstance Win32_VideoController -ErrorAction SilentlyContinue | "
                "Select-Object -ExpandProperty Name",
            ],
            capture_output=True,
            text=True,
            timeout=4.0,
            creationflags=CREATE_NO_WINDOW,
        )
        if proc.returncode != 0:
            return None
        names = [
            line.strip()
            for line in proc.stdout.splitlines()
            if line.strip() and "basic display" not in line.lower()
        ]
        return names[0] if names else None
    except Exception:
        return None


def read_windows_acpi_cpu_temp():
    if not IS_WINDOWS:
        return None
    ps_script = (
        "$t = Get-CimInstance -Namespace root/cimv2 -ClassName Win32_PerfFormattedData_Counters_ThermalZoneInformation -ErrorAction SilentlyContinue | "
        "Where-Object { $_.Temperature -gt 278 -and $_.Temperature -lt 395 } | "
        "Select-Object -ExpandProperty Temperature; "
        "if (-not $t) { "
        "$t = Get-CimInstance -Namespace root/wmi -ClassName MSAcpi_ThermalZoneTemperature -ErrorAction SilentlyContinue | "
        "ForEach-Object { $_.CurrentTemperature / 10.0 } | "
        "Where-Object { $_ -gt 278 -and $_ -lt 395 } "
        "}; "
        "if ($t) { [math]::Round((($t | Measure-Object -Maximum).Maximum - 273.15), 1) }"
    )
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps_script],
            capture_output=True,
            text=True,
            timeout=3.0,
            creationflags=CREATE_NO_WINDOW,
        )
        out = (proc.stdout or "").strip().replace(",", ".")
        if proc.returncode != 0 or not out:
            return None
        val = float(out.splitlines()[-1])
        if 10.0 <= val <= 120.0:
            return round(val, 1)
    except Exception:
        return None
    return None


def acpi_temp_worker():
    global latest_cpu_temp
    consecutive_misses = 0
    while True:
        val = read_windows_acpi_cpu_temp()
        with temp_lock:
            latest_cpu_temp = val
        if val is not None:
            consecutive_misses = 0
            time.sleep(3.0)
        else:
            consecutive_misses += 1
            # Jika BIOS laptop tidak mengekspos ACPI thermal zone, cek ulang tiap 60 detik
            time.sleep(60.0 if consecutive_misses >= 3 else 5.0)


def collect_metrics():
    global latest_stats, gpu_name_cached
    gpu_name_cached = detect_windows_gpu_name()
    gpu_mon = WindowsGpuMonitor()

    psutil.cpu_percent(interval=None, percpu=True)
    prev_net = psutil.net_io_counters()
    prev_disk = psutil.disk_io_counters()
    prev_time = time.time()

    while True:
        time.sleep(1)
        now = time.time()
        dt = max(now - prev_time, 0.001)

        cpu_per_core = psutil.cpu_percent(interval=None, percpu=True)
        cpu_percent = (
            sum(cpu_per_core) / len(cpu_per_core) if cpu_per_core else 0.0
        )
        cpu_freq = psutil.cpu_freq()
        freq_ghz = round(cpu_freq.current / 1000, 2) if cpu_freq else None

        mem = psutil.virtual_memory()
        gpu_load = gpu_mon.read_load()

        curr_net = psutil.net_io_counters()
        if curr_net and prev_net:
            dl_kbps = (curr_net.bytes_recv - prev_net.bytes_recv) / 1024 / dt
            ul_kbps = (curr_net.bytes_sent - prev_net.bytes_sent) / 1024 / dt
        else:
            dl_kbps = ul_kbps = 0.0
        prev_net = curr_net

        curr_disk = psutil.disk_io_counters()
        if curr_disk and prev_disk:
            read_mbs = (
                (curr_disk.read_bytes - prev_disk.read_bytes) / (1024 * 1024) / dt
            )
            write_mbs = (
                (curr_disk.write_bytes - prev_disk.write_bytes) / (1024 * 1024) / dt
            )
        else:
            read_mbs = write_mbs = 0.0
        prev_disk = curr_disk

        drives = []
        for part in psutil.disk_partitions(all=False):
            if "cdrom" in part.opts.lower() or part.fstype == "":
                continue
            try:
                usage = psutil.disk_usage(part.mountpoint)
                drives.append({
                    "name": part.mountpoint.rstrip("\\"),
                    "used_gb": round(usage.used / (1024 ** 3), 1),
                    "total_gb": round(usage.total / (1024 ** 3), 1),
                    "percent": round(usage.percent, 1),
                })
            except (PermissionError, OSError):
                continue

        batt = psutil.sensors_battery()
        battery_info = (
            {"percent": round(batt.percent), "plugged": bool(batt.power_plugged)}
            if batt
            else None
        )

        with temp_lock:
            cpu_temp = latest_cpu_temp

        snapshot = {
            "hostname": platform.node(),
            "uptime": format_uptime(time.time() - psutil.boot_time()),
            "cpu": {
                "percent": round(cpu_percent, 1),
                "cores": [round(c, 1) for c in cpu_per_core],
                "freq_ghz": freq_ghz,
                "temp_c": cpu_temp,
            },
            "gpu": {
                "name": gpu_name_cached,
                "load_percent": gpu_load,
            },
            "ram": {
                "percent": round(mem.percent, 1),
                "used_gb": round(mem.used / (1024 ** 3), 1),
                "total_gb": round(mem.total / (1024 ** 3), 1),
            },
            "network": {
                "dl_kbps": round(max(dl_kbps, 0), 1),
                "ul_kbps": round(max(ul_kbps, 0), 1),
            },
            "disk_io": {
                "read_mbs": round(max(read_mbs, 0), 2),
                "write_mbs": round(max(write_mbs, 0), 2),
            },
            "drives": drives,
            "battery": battery_info,
        }

        with stats_lock:
            latest_stats = snapshot
        prev_time = now


def press_virtual_key(vk_code, times=1):
    for _ in range(times):
        user32.keybd_event(vk_code, 0, KEYEVENTF_EXTENDEDKEY, 0)
        time.sleep(0.02)
        user32.keybd_event(vk_code, 0, KEYEVENTF_EXTENDEDKEY | KEYEVENTF_KEYUP, 0)
        if times > 1:
            time.sleep(0.03)


def trigger_sleep_delayed(delay=0.8):
    def worker():
        time.sleep(delay)
        powrprof.SetSuspendState(False, False, False)

    threading.Thread(target=worker, daemon=True).start()


def remaining_unlock_seconds():
    until = session.get("unlocked_until", 0)
    rem = int(until - time.time())
    if rem <= 0:
        session.pop("unlocked_until", None)
        return 0
    return rem


def get_lockout_remaining(ip):
    now = time.time()
    with auth_lock:
        entry = failed_attempts.get(ip)
        if not entry or entry["locked_until"] <= now:
            return 0
        return int(entry["locked_until"] - now) + 1


def record_pin_attempt(ip, is_valid):
    now = time.time()
    with auth_lock:
        entry = failed_attempts.get(ip, {"count": 0, "locked_until": 0})
        if entry["locked_until"] > now:
            return int(entry["locked_until"] - now) + 1, 0
        if entry["locked_until"] > 0 and now >= entry["locked_until"]:
            entry = {"count": 0, "locked_until": 0}

        if is_valid:
            failed_attempts.pop(ip, None)
            return 0, MAX_FAILED_ATTEMPTS

        entry["count"] += 1
        if entry["count"] >= MAX_FAILED_ATTEMPTS:
            entry["locked_until"] = now + LOCKOUT_SECONDS
            failed_attempts[ip] = entry
            return LOCKOUT_SECONDS, 0

        failed_attempts[ip] = entry
        return 0, MAX_FAILED_ATTEMPTS - entry["count"]


MEDIA_VOLUME_MAP = {
    "vol_mute": (VK_VOLUME_MUTE, 1, "Audio mute / unmute"),
    "vol_down": (VK_VOLUME_DOWN, 1, "Volume diturunkan"),
    "vol_up": (VK_VOLUME_UP, 1, "Volume dinaikkan"),
    "media_prev": (VK_MEDIA_PREV_TRACK, 1, "Media sebelumnya"),
    "media_play_pause": (VK_MEDIA_PLAY_PAUSE, 1, "Play / Pause dikirim"),
    "media_next": (VK_MEDIA_NEXT_TRACK, 1, "Media berikutnya"),
}


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/stats")
def api_stats():
    with stats_lock:
        return jsonify(latest_stats)


@app.route("/api/control/status")
def control_status():
    rem = remaining_unlock_seconds()
    ip = request.remote_addr or "unknown"
    return jsonify({
        "unlocked": rem > 0,
        "remaining_sec": rem,
        "locked_out_sec": get_lockout_remaining(ip),
    })


@app.route("/api/control/unlock", methods=["POST"])
def control_unlock():
    ip = request.remote_addr or "unknown"
    locked_out = get_lockout_remaining(ip)
    if locked_out > 0:
        return jsonify({
            "ok": False,
            "error": f"Terlalu banyak percobaan. Tunggu {locked_out} detik.",
            "locked_out_sec": locked_out,
        }), 429

    data = request.get_json(silent=True) or {}
    pin = data.get("pin", "")
    if not isinstance(pin, str) or not pin:
        return jsonify({"ok": False, "error": "Masukkan PIN terlebih dahulu."}), 400

    is_valid = len(pin) <= 32 and hmac.compare_digest(
        pin.encode("utf-8"), CONTROL_PIN.encode("utf-8")
    )
    lock_sec, attempts_left = record_pin_attempt(ip, is_valid)

    if is_valid:
        session["unlocked_until"] = time.time() + UNLOCK_TTL_SECONDS
        return jsonify({
            "ok": True,
            "unlocked": True,
            "remaining_sec": UNLOCK_TTL_SECONDS,
        })

    if lock_sec > 0:
        return jsonify({
            "ok": False,
            "error": f"PIN salah 5x. Akses dibekukan {lock_sec} detik.",
            "locked_out_sec": lock_sec,
            "attempts_left": 0,
        }), 429

    return jsonify({
        "ok": False,
        "error": f"PIN salah. Sisa percobaan: {attempts_left}",
        "attempts_left": attempts_left,
        "locked_out_sec": 0,
    }), 401


@app.route("/api/control/lock", methods=["POST"])
def control_lock():
    session.clear()
    return jsonify({"ok": True, "unlocked": False, "remaining_sec": 0})


@app.route("/api/control/action", methods=["POST"])
def control_action():
    rem = remaining_unlock_seconds()
    if rem <= 0:
        return jsonify({
            "ok": False,
            "unlocked": False,
            "error": "Sesi kontrol terkunci. Masukkan PIN terlebih dahulu.",
        }), 401

    if not IS_WINDOWS:
        return jsonify({
            "ok": False,
            "error": "Kontrol sistem hanya didukung di Windows.",
        }), 501

    data = request.get_json(silent=True) or {}
    action = data.get("action", "")

    if action in MEDIA_VOLUME_MAP:
        vk_code, times, msg = MEDIA_VOLUME_MAP[action]
        press_virtual_key(vk_code, times)
        return jsonify({
            "ok": True,
            "message": msg,
            "unlocked": True,
            "remaining_sec": rem,
        })

    if action == "lock":
        user32.LockWorkStation()
        return jsonify({
            "ok": True,
            "message": "Layar Windows dikunci",
            "unlocked": True,
            "remaining_sec": rem,
        })

    if action == "sleep":
        session.clear()
        trigger_sleep_delayed(0.8)
        return jsonify({
            "ok": True,
            "message": "Laptop masuk mode Sleep...",
            "unlocked": False,
            "remaining_sec": 0,
        })

    return jsonify({"ok": False, "error": "Aksi tidak dikenali."}), 400


@app.route("/manifest.json")
def manifest():
    return jsonify({
        "name": "PC Dashboard",
        "short_name": "PC Dash",
        "start_url": "/",
        "display": "fullscreen",
        "orientation": "landscape",
        "background_color": "#06090f",
        "theme_color": "#06090f",
        "icons": [
            {
                "src": "/icon.svg",
                "sizes": "any",
                "type": "image/svg+xml",
            }
        ],
    })


@app.route("/icon.svg")
def app_icon():
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128">'
        '<rect width="128" height="128" rx="28" fill="#0b111c"/>'
        '<circle cx="64" cy="64" r="38" fill="none" stroke="#1f2c3f" stroke-width="12"/>'
        '<path d="M37 91 A38 38 0 1 1 91 91" fill="none" stroke="#38bdf8" stroke-width="12" stroke-linecap="round"/>'
        '<circle cx="64" cy="64" r="8" fill="#34d399"/>'
        '</svg>'
    )
    return app.response_class(svg, mimetype="image/svg+xml")


if __name__ == "__main__":
    threading.Thread(target=acpi_temp_worker, daemon=True).start()
    threading.Thread(target=collect_metrics, daemon=True).start()
    app.run(host="0.0.0.0", port=5000, debug=False, threaded=True)