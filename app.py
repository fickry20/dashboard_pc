import ctypes
import hmac
import os
import platform
import secrets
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

latest_stats = {}
stats_lock = threading.Lock()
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


def collect_metrics():
    global latest_stats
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

        snapshot = {
            "hostname": platform.node(),
            "uptime": format_uptime(time.time() - psutil.boot_time()),
            "cpu": {
                "percent": round(cpu_percent, 1),
                "cores": [round(c, 1) for c in cpu_per_core],
                "freq_ghz": freq_ghz,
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
    "vol_down": (VK_VOLUME_DOWN, 1, "Volume diturunkan"),  # ubah 1 ke 2/3 jika kurang besar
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


if __name__ == "__main__":
    worker = threading.Thread(target=collect_metrics, daemon=True)
    worker.start()
    app.run(host="0.0.0.0", port=5000, debug=False, threaded=True)