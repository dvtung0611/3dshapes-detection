# pi_esp32_comm.py
#
# Raspberry Pi 5 <-> ESP32-S3 communication bridge.
# Handles:
#   - USB serial (CDC ACM) hot-plug detection with a virtual ESP32 fallback.
#   - Multi-object YOLO tracking: sequential IDs (1, 2, 3...), 1 s confirmation,
#     per-object snapshot capture and dispatch to the ESP32 countdown sorter.
#   - Cylinder push / miss feedback and conveyor telemetry from the ESP32.
#   - Active object registry (id, shape, remaining count) shared with the web UI.

import json
import time
import threading

try:
    import serial
    from serial.tools import list_ports
except ImportError:
    serial = None
    list_ports = None


def _log_ts():
    """Wall-clock timestamp (HH:MM:SS.mmm) for log correlation with the ESP32 log."""
    t = time.time()
    return time.strftime("%H:%M:%S", time.localtime(t)) + f".{int((t % 1) * 1000):03d}"


# ==================================================
# CONFIGURATION
# ==================================================

BAUDRATE = 115200

CONFIRM_TIME = 0.5       # Object must stay stable for 0.5 s before it is confirmed
LOST_TIMEOUT = 0.20      # Track is dropped after 0.20 s without a matching detection
TRACK_IOU_MIN = 0.20     # Minimum IoU to match a detection to an existing track
TRACK_CENTER_FACTOR = 0.60  # Fallback match: center distance <= factor * max box side (px)

CLASS_NAMES = {
    0: "Cuboid",
    1: "Cube",
    2: "Cylinder",
}

# Fixed cylinder assignment matching ESP32 firmware (MASK1/MASK2/MASK3):
#   Cylinder 1 -> Cube     (class_id 1)
#   Cylinder 2 -> Cylinder (class_id 2)
#   Cylinder 3 -> Cuboid   (class_id 0)
CLASS_TO_CYLINDER = {
    0: 3,
    1: 1,
    2: 2,
}
FIXED_CYLINDER_TO_CLASS = {
    cyl: cid for cid, cyl in CLASS_TO_CYLINDER.items()
}

# 3 Conveyor Speed Presets (% PWM)
SPEED_PRESETS = {
    "slow": 30,
    "medium": 60,
    "fast": 90,
}

# Linear belt speed (m/s) at 100% PWM.
# With 0.20 m/s @ 100% PWM:
#   - Slow   (30% PWM) = 0.06 m/s
#   - Medium (60% PWM) = 0.12 m/s
#   - Fast   (90% PWM) = 0.18 m/s
# (Adjust this constant to the value measured on the real conveyor)
MAX_SPEED_AT_100_PWM_MS = 0.20

# Simulated travel time per sensor when testing without a real ESP32 (seconds)
VIRTUAL_SENSOR_INTERVAL_SEC = 0.45


def pwm_to_ms(pwm_percent):
    """Convert PWM duty (%) to linear belt speed (m/s)."""
    return round((max(0.0, float(pwm_percent)) / 100.0) * MAX_SPEED_AT_100_PWM_MS, 3)


def speed_level_from_pwm(pwm_percent):
    """Return the speed level name (slow / medium / fast / stopped) for a PWM duty."""
    pct = float(pwm_percent)
    if pct <= 0.5:
        return "stopped"
    closest = min(SPEED_PRESETS.items(), key=lambda kv: abs(pct - kv[1]))
    return closest[0]


# ==================================================
# USB PORT DETECTION (PRIORITIZE ESPRESSIF USB OTG)
# ==================================================

def find_esp32_port():
    """
    Prefer the ESP32-S3 native USB OTG port (Espressif VID 0x303A), then fall
    back to generic ttyACM / ttyUSB devices.
    """
    if list_ports is None:
        return None

    try:
        ports = list(list_ports.comports())
    except Exception:
        return None

    # 1. Highest priority: Espressif native USB VID (0x303A) on ttyACM / COM
    for port in ports:
        if getattr(port, "vid", None) == 0x303A and "ttyACM" in str(port.device):
            return port.device

    for port in ports:
        if getattr(port, "vid", None) == 0x303A:
            return port.device

    # 2. Fallback on Linux Raspberry Pi: CDC ACM port (/dev/ttyACM*)
    for port in ports:
        if "ttyACM" in str(port.device):
            return port.device

    # 3. Fallback for boards using a USB-UART bridge (/dev/ttyUSB*)
    for port in ports:
        if "ttyUSB" in str(port.device):
            return port.device

    return None


# ==================================================
# HELPER: PARSE CYLINDER PUSH / MISS FEEDBACK
# ==================================================

def parse_cylinder_feedback(line):
    """
    Parse an ESP32 cylinder feedback line, e.g.:
      "xilanh1:y, xilanh2:n, xilanh3:n, class_id:0, id:5"
      "xilanh1:n, xilanh2:n, xilanh3:n, class_id:0, id:5, miss:y, miss_cylinder:1"
      "xilanh1:n, xilanh2:y, xilanh3:n"
    Returns a dict, or None if the line is not a cylinder feedback message.
    """
    lower = line.lower()
    if "xilanh1:" not in lower and "xilanh2:" not in lower and "xilanh3:" not in lower:
        return None

    cylinders = {
        "xilanh1": False,
        "xilanh2": False,
        "xilanh3": False,
    }
    class_id_raw = None
    object_id = None
    is_miss = False
    miss_cylinder = None

    parts = [part.strip() for part in line.split(",") if part.strip()]
    for part in parts:
        if ":" not in part:
            continue
        key, val = part.split(":", 1)
        key_clean = key.strip().lower()
        val_clean = val.strip().lower()

        if key_clean in cylinders:
            cylinders[key_clean] = val_clean in ("y", "yes", "1", "true")
        elif key_clean == "class_id":
            class_id_raw = val.strip()
        elif key_clean == "id":
            try:
                object_id = int(val_clean)
            except ValueError:
                object_id = None
        elif key_clean == "miss":
            is_miss = val_clean in ("y", "yes", "1", "true")
        elif key_clean == "miss_cylinder":
            try:
                miss_cylinder = int(val_clean)
            except ValueError:
                miss_cylinder = None

    pushed_numbers = [
        idx for idx, name in enumerate(("xilanh1", "xilanh2", "xilanh3"), start=1)
        if cylinders[name]
    ]

    return {
        "cylinders": cylinders,
        "pushed_cylinders": pushed_numbers,
        "class_id_raw": class_id_raw,
        "id": object_id,
        "miss": is_miss,
        "miss_cylinder": miss_cylinder,
        "raw": line,
    }


# ==================================================
# TRACKING GEOMETRY HELPERS
# ==================================================

def _box_iou(a, b):
    """IoU of two (x1, y1, x2, y2) boxes."""
    if a is None or b is None:
        return 0.0
    ax1, ay1, ax2, ay2 = a
    bx1, by1, bx2, by2 = b
    inter_x1 = max(ax1, bx1)
    inter_y1 = max(ay1, by1)
    inter_x2 = min(ax2, bx2)
    inter_y2 = min(ay2, by2)
    inter_w = max(0.0, inter_x2 - inter_x1)
    inter_h = max(0.0, inter_y2 - inter_y1)
    inter = inter_w * inter_h
    if inter <= 0.0:
        return 0.0
    area_a = max(0.0, ax2 - ax1) * max(0.0, ay2 - ay1)
    area_b = max(0.0, bx2 - bx1) * max(0.0, by2 - by1)
    union = area_a + area_b - inter
    return inter / union if union > 0.0 else 0.0


def _box_center_size(box):
    if box is None:
        return None, 0.0
    x1, y1, x2, y2 = box
    cx = (x1 + x2) * 0.5
    cy = (y1 + y2) * 0.5
    size = max(abs(x2 - x1), abs(y2 - y1))
    return (cx, cy), size


def _match_score(track_box, det_box):
    """Similarity score in [0, 1] for associating a detection with a track."""
    if track_box is None or det_box is None:
        return 0.0
    iou = _box_iou(track_box, det_box)
    if iou >= TRACK_IOU_MIN:
        return iou
    tc, ts = _box_center_size(track_box)
    dc, ds = _box_center_size(det_box)
    ref = max(ts, ds, 1.0)
    dist = ((tc[0] - dc[0]) ** 2 + (tc[1] - dc[1]) ** 2) ** 0.5
    if dist <= TRACK_CENTER_FACTOR * ref:
        return 0.01 + 0.04 * (1.0 - dist / (TRACK_CENTER_FACTOR * ref))
    return 0.0


# ==================================================
# PI <-> ESP32 COMMUNICATION (USB HOTPLUG + VIRTUAL)
# ==================================================

class PiESP32Comm:

    def __init__(
        self,
        port=None,
        on_cylinder_push=None,
        on_telemetry=None,
        on_detection=None,
        on_connection_change=None,
        on_snapshot_capture=None,
        allow_virtual=True,
    ):
        self.on_cylinder_push = on_cylinder_push
        self.on_telemetry = on_telemetry
        self.on_detection = on_detection
        self.on_connection_change = on_connection_change
        self.on_snapshot_capture = on_snapshot_capture
        self.allow_virtual = allow_virtual
        self._fixed_port = port

        self.tx_lock = threading.Lock()
        self.state_lock = threading.RLock()
        self.virtual_wake_event = threading.Event()

        self.ser = None
        self.port = None
        self.virtual_mode = False
        self._ever_had_hardware = False

        # Detection state (works independently of the conveyor state)
        self.detection_enabled = True
        self.tracks = []              # Camera tracks, see _create_track()
        self.active_objects = {}      # id -> active object registry shared with the web UI
        self._next_object_id = 1
        self._suppress_feedback_until = 0.0  # ignore stale ESP32 feedback right after a batch reset
        self._last_metrics_push = 0.0
        self._last_vision_stage = "idle"
        self._last_vision_class = None
        self._last_vision_conf = None
        self._last_vision_object_id = None
        self._last_vision_snapshot_url = None

        # Pushed object counters & conveyor telemetry state
        self.pushed_counts = {
            "Cuboid": 0,
            "Cube": 0,
            "Cylinder": 0,
        }
        self.cylinder_to_class = dict(FIXED_CYLINDER_TO_CLASS)

        # Default preset: Medium (60% PWM)
        self.conveyor_speed = 0.0
        self.target_speed = SPEED_PRESETS["medium"]
        self.speed_level = "medium"
        self.system_mode = "stopped"
        self.system_running = False
        self._last_logged_mode = None
        self._last_logged_target = None

        self.running = True

        detected_port = port if port is not None else find_esp32_port()
        if detected_port is not None and serial is not None and self._open_serial_port(detected_port):
            self.virtual_mode = False
            self._ever_had_hardware = True
            print(f"[USB] Connected to ESP32-S3 on {self.port}")
        else:
            if not allow_virtual:
                raise RuntimeError(
                    "ESP32 USB serial port not found. Check the USB OTG cable and ESP32 port."
                )
            self.virtual_mode = True
            self.port = "VIRTUAL_ESP32"
            self.conveyor_speed = float(SPEED_PRESETS["medium"])
            self.system_mode = "automatic"
            self.system_running = True
            print(
                "[VIRTUAL ESP32] ESP32 not connected -> Virtual ESP32 simulation enabled "
                "(switches to real hardware automatically as soon as the USB OTG cable is plugged in!)."
            )

        # Unified manager thread: real USB reading + auto reconnect / hot-plug + virtual simulation
        self.comm_thread = threading.Thread(
            target=self._comm_manager_loop,
            daemon=True,
        )
        self.comm_thread.start()

    # --------------------------------------------------
    # SERIAL OPEN / CLOSE & HOTPLUG HELPERS
    # --------------------------------------------------

    def _open_serial_port(self, port_name):
        if serial is None or not port_name:
            return False
        try:
            ser = serial.Serial(
                port=port_name,
                baudrate=BAUDRATE,
                timeout=0.03,
                write_timeout=0.3,
                rtscts=False,
                dsrdtr=False,
            )
            # CH343 USB-UART bridge (VID 0x1A86) wires RTS->EN, DTR->IO0 through an
            # auto-reset circuit. If RTS=True the ESP32-S3 stays held in reset, so both
            # RTS and DTR must be lowered for the chip to run normally from flash.
            # Native USB OTG (0x303A) is not affected.
            try:
                ser.rts = False
            except Exception:
                pass
            try:
                ser.dtr = False
            except Exception:
                pass
            time.sleep(0.6)
            try:
                ser.reset_input_buffer()
            except Exception:
                pass

            with self.tx_lock:
                self.ser = ser
                self.port = port_name

            # Ask the ESP32 to send its real status and sync the selected speed level
            self._send_json_command({"event": "get_status"})
            return True
        except Exception as err:
            print(f"[USB WARN] Could not open port {port_name}: {err}")
            return False

    def _close_serial_port(self):
        with self.tx_lock:
            ser = self.ser
            self.ser = None
        if ser is not None:
            try:
                ser.close()
            except Exception:
                pass

    def _notify_connection(self, connected, virtual=False):
        if self.on_connection_change is not None:
            try:
                self.on_connection_change(bool(connected), virtual=bool(virtual))
            except Exception as err:
                print(f"[CALLBACK ERROR] on_connection_change: {err}")

    # --------------------------------------------------
    # ACTIVE OBJECTS SNAPSHOT
    # --------------------------------------------------

    def _active_objects_snapshot_unlocked(self):
        items = []
        for obj in sorted(self.active_objects.values(), key=lambda o: o["id"]):
            items.append({
                "id": obj["id"],
                "class_id": obj["class_id"],
                "shape": obj["shape"],
                "target_cylinder": obj["target_cylinder"],
                "count": obj["count"],
                "state": obj["state"],
                "snapshot_url": obj.get("snapshot_url"),
            })
        return items

    def _active_objects_snapshot(self):
        with self.state_lock:
            return self._active_objects_snapshot_unlocked()

    # --------------------------------------------------
    # DETECTION EVENT CALLBACK HELPER
    # --------------------------------------------------

    def _emit_detection(
        self,
        stage,
        class_id=None,
        confidence=None,
        fps=None,
        inference_ms=None,
        conveyor_running=None,
        snapshot_url=None,
        object_id=None,
        update_kind=None,
    ):
        if update_kind is None:
            self._last_vision_stage = stage
        if self.on_detection is None:
            return
        shape_name = CLASS_NAMES.get(class_id) if class_id in CLASS_NAMES else None
        target_cyl = CLASS_TO_CYLINDER.get(class_id) if class_id in CLASS_NAMES else None
        if conveyor_running is None:
            with self.state_lock:
                conveyor_running = bool(self.system_running)
        payload = {
            "stage": stage,
            "class_id": class_id,
            "shape": shape_name,
            "target_cylinder": target_cyl,
            "confidence": round(float(confidence), 3) if confidence is not None else None,
            "fps": round(float(fps), 1) if fps is not None else None,
            "inference_ms": round(float(inference_ms), 1) if inference_ms is not None else None,
            "conveyor_running": bool(conveyor_running),
            "snapshot_url": snapshot_url,
            "object_id": object_id,
            "active_objects": self._active_objects_snapshot(),
            "update_kind": update_kind,
            "timestamp": time.time(),
        }
        try:
            self.on_detection(payload)
        except Exception as callback_err:
            print(f"[CALLBACK ERROR] on_detection: {callback_err}")

    def _emit_active_objects_update(self):
        """Push the current active-object list to the web UI without changing vision stage."""
        self._emit_detection(
            self._last_vision_stage or "idle",
            class_id=self._last_vision_class,
            confidence=self._last_vision_conf,
            object_id=self._last_vision_object_id,
            snapshot_url=self._last_vision_snapshot_url,
            update_kind="progress",
        )

    # --------------------------------------------------
    # UNIFIED USB + HOTPLUG + VIRTUAL MANAGER LOOP
    # --------------------------------------------------

    def _comm_manager_loop(self):
        last_hotplug_scan = 0.0

        while self.running:
            # Mode 1: Virtual simulation (no real ESP32 has been connected yet)
            if self.virtual_mode:
                now_mono = time.monotonic()
                # Every 2 seconds check whether the real ESP32-S3 has just been plugged in
                if serial is not None and (now_mono - last_hotplug_scan) >= 2.0:
                    last_hotplug_scan = now_mono
                    candidate_port = self._fixed_port or find_esp32_port()
                    if candidate_port and self._open_serial_port(candidate_port):
                        with self.state_lock:
                            self.virtual_mode = False
                            self._ever_had_hardware = True
                            self.conveyor_speed = 0.0
                            self.system_running = False
                            self.system_mode = "stopped"
                            self._clear_in_transit_objects_unlocked()
                            lvl = self.speed_level
                        print(f"[USB HOTPLUG] ESP32-S3 detected at {candidate_port} -> switching to real hardware control!")
                        self._notify_connection(True, virtual=False)
                        self.send_speed_level(lvl)
                        continue

                self._step_virtual_telemetry()
                continue

            # Mode 2: Real ESP32-S3 hardware (auto-reconnects if the cable loosens / EMI)
            if self.ser is None:
                candidate_port = self._fixed_port or find_esp32_port()
                if candidate_port and self._open_serial_port(candidate_port):
                    with self.state_lock:
                        lvl = self.speed_level
                    print(f"[USB RECONNECT] Reconnected to ESP32-S3 at {candidate_port}!")
                    self._notify_connection(True, virtual=False)
                    self.send_speed_level(lvl)
                else:
                    time.sleep(1.0)
                continue

            # Read feedback lines from the ESP32-S3 over USB OTG
            try:
                line = self.ser.readline()
                if not line:
                    continue

                response = line.decode("utf-8", errors="ignore").strip()
                if not response:
                    continue

                if response.startswith("ACK:"):
                    print(f"[ACK] {response[4:]}")
                    continue

                cyl_parsed = parse_cylinder_feedback(response)
                if cyl_parsed is not None:
                    self._handle_cylinder_feedback(cyl_parsed)
                    continue

                try:
                    data = json.loads(response)
                    if isinstance(data, dict) and data.get("event") == "telemetry":
                        self._handle_telemetry(data)
                    elif isinstance(data, dict) and data.get("event") == "object_progress":
                        self._handle_object_progress(data)
                    else:
                        print(f"[ESP32 RX] {data}")
                except json.JSONDecodeError:
                    print(f"[ESP32 RX] {response}")

            except Exception as error:
                if not self.running:
                    break
                print(f"[USB DISCONNECTED] Lost connection to ESP32 temporarily ({error}). Waiting to reconnect...")
                self._close_serial_port()
                with self.state_lock:
                    self.conveyor_speed = 0.0
                    self.system_running = False
                    self.system_mode = "stopped"
                    self._on_conveyor_stopped_unlocked()
                self._notify_connection(False, virtual=False)
                time.sleep(0.8)

    def _step_virtual_telemetry(self):
        with self.state_lock:
            configured_target = int(self.target_speed)
            effective_target = float(configured_target) if self.system_running else 0.0
            current = self.conveyor_speed

            step = 5.0
            if abs(effective_target - current) <= step:
                current = effective_target
            elif current < effective_target:
                current += step
            else:
                current -= step

            self.conveyor_speed = round(current, 1)
            running = self.system_running
            mode = "automatic" if running else "stopped"
            is_ramping = abs(effective_target - current) > 0.05

        self._handle_telemetry({
            "speed": current,
            "target_speed": configured_target,
            "mode": mode,
            "running": running,
        })

        wait_sec = 0.10 if is_ramping else 0.40
        self.virtual_wake_event.wait(timeout=wait_sec)
        self.virtual_wake_event.clear()

    def _simulate_virtual_push(self, object_id, class_id):
        """
        Simulate the sensor countdown and cylinder push in virtual mode.
        Detection confirmation at Sensor 1 counts as the Sensor 1 pass (count starts at
        target_cylinder - 1), so the object only passes sensors 2..target_cylinder.
        When count reaches 0 the target cylinder pushes it.
        """
        cyl = CLASS_TO_CYLINDER[class_id]
        remaining = max(0, cyl - 1)

        with self.state_lock:
            if not (self.running and self.virtual_mode and self.system_running):
                return
            obj = self.active_objects.get(object_id)
            if obj is None:
                return
            obj["count"] = remaining
        print(
            f"[VIRTUAL SENSOR] id={object_id} {CLASS_NAMES[class_id]} passed sensor 1 "
            f"-> count={remaining}"
        )
        self._emit_active_objects_update()

        push_sensor = 1
        for sensor in range(2, cyl + 1):
            time.sleep(VIRTUAL_SENSOR_INTERVAL_SEC)
            with self.state_lock:
                can_push = self.running and self.virtual_mode and self.system_running
            if not can_push:
                return

            remaining = max(0, remaining - 1)
            with self.state_lock:
                obj = self.active_objects.get(object_id)
                if obj is None:
                    return
                obj["count"] = remaining
            print(
                f"[VIRTUAL SENSOR] id={object_id} {CLASS_NAMES[class_id]} passed sensor {sensor} "
                f"-> count={remaining}"
            )
            self._emit_active_objects_update()
            push_sensor = sensor

        if cyl == 1:
            # Cube: the push is scheduled at detection confirmation and fires after
            # position_delay_1 (500 ms), which the virtual interval approximates.
            time.sleep(VIRTUAL_SENSOR_INTERVAL_SEC)
            with self.state_lock:
                can_push = self.running and self.virtual_mode and self.system_running
            if not can_push:
                return

        raw_line = (
            f"xilanh1:{'y' if push_sensor == 1 else 'n'}, "
            f"xilanh2:{'y' if push_sensor == 2 else 'n'}, "
            f"xilanh3:{'y' if push_sensor == 3 else 'n'}, "
            f"class_id:{class_id}, id:{object_id}"
        )
        parsed = parse_cylinder_feedback(raw_line)
        if parsed is not None:
            self._handle_cylinder_feedback(parsed)

    # --------------------------------------------------
    # LOW-LEVEL JSON SENDER
    # --------------------------------------------------

    def _send_json_command(self, payload):
        if self.virtual_mode:
            return True

        message = (json.dumps(payload, separators=(",", ":")) + "\n").encode("utf-8")

        with self.tx_lock:
            ser = self.ser
            if ser is None:
                return False
            try:
                ser.write(message)
                ser.flush()
                return True
            except Exception as error:
                print(f"[USB TX ERROR] {error}")
                try:
                    ser.close()
                except Exception:
                    pass
                self.ser = None

        self._notify_connection(False, virtual=False)
        return False

    def _send_json_command_async(self, payload, log_msg=None):
        """Send a USB command on a worker thread so the API responds immediately."""
        if self.virtual_mode:
            return True
        if self.ser is None:
            return False

        def _worker():
            if self._send_json_command(payload) and log_msg:
                print(log_msg)

        threading.Thread(target=_worker, daemon=True).start()
        return True

    # --------------------------------------------------
    # SEND OBJECT CLASS & CONVEYOR COMMANDS
    # --------------------------------------------------

    def send_object(self, class_id, object_id=None):
        if class_id not in CLASS_NAMES:
            print(f"[ERROR] Invalid class ID: {class_id}")
            return False

        with self.state_lock:
            if not self.detection_enabled or not self.system_running:
                return False
            is_virtual = self.virtual_mode
            id_label = object_id if object_id is not None else "-"

        if is_virtual:
            print(
                f"[VIRTUAL TX] id={id_label} {CLASS_NAMES[class_id]} "
                f"| class_id={class_id} -> simulating Cylinder {CLASS_TO_CYLINDER[class_id]} push"
            )
            with self.state_lock:
                obj = self.active_objects.get(object_id)
                if obj is not None:
                    obj["state"] = "in_transit"
            threading.Thread(
                target=self._simulate_virtual_push,
                args=(object_id, class_id),
                daemon=True,
            ).start()
            return True

        payload = {
            "event": "new_object",
            "class_id": str(class_id),
            "id": int(object_id) if object_id is not None else 0,
        }

        if self._send_json_command(payload):
            with self.state_lock:
                obj = self.active_objects.get(object_id)
                if obj is not None:
                    obj["state"] = "in_transit"
            print(
                f"[TX] {_log_ts()} id={id_label} {CLASS_NAMES[class_id]} "
                f"| class_id={class_id} -> Cylinder {CLASS_TO_CYLINDER[class_id]}"
            )
            return True

        return False

    def _dispatch_confirmed_waiting_objects_if_any(self):
        """Dispatch confirmed objects that are still waiting under the camera when the belt starts."""
        waiting = []
        with self.state_lock:
            if not (self.detection_enabled and self.system_running):
                return
            for track in self.tracks:
                if track["confirmed"] and not track["dispatched"] and track["sent_class"] in CLASS_NAMES:
                    waiting.append((track["id"], track["sent_class"]))
                    track["dispatched"] = True

        for object_id, cid in waiting:
            if not self.send_object(cid, object_id=object_id):
                with self.state_lock:
                    for track in self.tracks:
                        if track["id"] == object_id:
                            track["dispatched"] = False
            else:
                with self.state_lock:
                    obj = self.active_objects.get(object_id)
                    if obj is not None:
                        obj["state"] = "in_transit"

    def send_speed_level(self, level):
        """
        Set the conveyor speed level:
          - 'slow'   -> 30% PWM (0.06 m/s)
          - 'medium' -> 60% PWM (0.12 m/s)
          - 'fast'   -> 90% PWM (0.18 m/s)
        """
        lvl = str(level).strip().lower()
        if lvl not in SPEED_PRESETS:
            print(f"[ERROR] Invalid speed level: {level} (expected slow, medium, fast)")
            return False

        pwm_val = SPEED_PRESETS[lvl]

        with self.state_lock:
            self.speed_level = lvl
            self.target_speed = pwm_val
            is_virtual = self.virtual_mode

        if is_virtual:
            self.virtual_wake_event.set()
            print(
                f"[VIRTUAL SPEED] Level={lvl.upper()} "
                f"({pwm_val}% PWM ~ {pwm_to_ms(pwm_val):.2f} m/s)"
            )
            return True

        payload = {
            "event": "set_speed",
            "level": lvl,
            "speed": pwm_val,
        }
        log_msg = (
            f"[TX] Set speed level = {lvl.upper()} "
            f"({pwm_val}% PWM ~ {pwm_to_ms(pwm_val):.2f} m/s)"
        )
        return self._send_json_command_async(payload, log_msg=log_msg)

    def send_speed(self, speed_or_level):
        """Accept a level name ('slow'/'medium'/'fast') or a PWM percentage (30/60/90)."""
        if isinstance(speed_or_level, str) and speed_or_level.strip().lower() in SPEED_PRESETS:
            return self.send_speed_level(speed_or_level)

        pct = float(speed_or_level)
        lvl = speed_level_from_pwm(pct)
        if lvl == "stopped":
            return self.send_running_state(False)
        return self.send_speed_level(lvl)

    def send_running_state(self, running):
        """
        Send a start/stop command for the conveyor to the ESP32.
        IMPORTANT: stopping the conveyor does NOT disable or clear AI camera detection.
        """
        run_bool = bool(running)

        with self.state_lock:
            if not self.virtual_mode and self.ser is None:
                print("[USB WARN] Cannot start/stop the conveyor because the ESP32 is not connected over USB.")
                return False
            self.system_running = run_bool
            self.system_mode = "automatic" if run_bool else "stopped"
            if not run_bool:
                self._on_conveyor_stopped_unlocked()
            is_virtual = self.virtual_mode

        if is_virtual:
            self.virtual_wake_event.set()
            print(f"[VIRTUAL STATE] Conveyor running = {run_bool}")
            if run_bool:
                self._dispatch_confirmed_waiting_objects_if_any()
            else:
                self._emit_active_objects_update()
            return True

        payload = {
            "event": "set_state",
            "running": run_bool,
        }
        ok = self._send_json_command(payload)
        if ok:
            print(f"[TX] Set conveyor running = {run_bool}")
            if run_bool:
                self._dispatch_confirmed_waiting_objects_if_any()
            else:
                self._emit_active_objects_update()
        return ok

    def set_detection_enabled(self, enabled):
        """Enable / pause AI detection independently of the conveyor."""
        en_bool = bool(enabled)
        with self.state_lock:
            self.detection_enabled = en_bool
            self._reset_tracks_unlocked()
            self._clear_waiting_objects_unlocked()
            is_running = self.system_running
        status_label = "ENABLED" if en_bool else "PAUSED"
        print(f"[DETECT] Object recognition = {status_label} (Conveyor running={is_running})")
        self._emit_detection("idle" if en_bool else "paused", conveyor_running=is_running)
        return True

    def is_detection_enabled(self):
        with self.state_lock:
            return self.detection_enabled

    def reset_pushed_counts(self):
        # Clear the ESP32 tracked object list and all 3 sensor cursors first, so no
        # object from the previous batch can still be counted or pushed.
        if not self.virtual_mode:
            self._send_json_command({"event": "reset_batch"})
        with self.state_lock:
            for key in self.pushed_counts:
                self.pushed_counts[key] = 0
            self._reset_tracks_unlocked()
            self.active_objects.clear()
            self._next_object_id = 1
            # Ignore cylinder feedback still in flight from the previous batch
            self._suppress_feedback_until = time.monotonic() + 0.25
        print("[COUNTS] Reset pushed object counters, active objects, tracks & ESP32 object list")
        self._emit_active_objects_update()
        return True

    # --------------------------------------------------
    # HANDLE CYLINDER FEEDBACK, PROGRESS & TELEMETRY
    # --------------------------------------------------

    def _handle_cylinder_feedback(self, parsed):
        if time.monotonic() < self._suppress_feedback_until:
            print(f"[COUNTS] Ignored stale cylinder feedback right after batch reset: {parsed['raw']}")
            return
        pushed_cylinders = parsed["pushed_cylinders"]
        class_id_raw = parsed["class_id_raw"]
        object_id = parsed.get("id")
        is_miss = bool(parsed.get("miss"))
        miss_cylinder = parsed.get("miss_cylinder")
        shape_name = None
        is_manual = class_id_raw == "manual"

        with self.state_lock:
            removed_obj = self.active_objects.pop(object_id, None) if object_id is not None else None
            if class_id_raw in ("0", "1", "2"):
                cid = int(class_id_raw)
                shape_name = CLASS_NAMES[cid]
            elif removed_obj is not None:
                shape_name = removed_obj.get("shape")
            elif not is_manual and pushed_cylinders:
                mapped_cid = self.cylinder_to_class.get(pushed_cylinders[0])
                if mapped_cid in CLASS_NAMES:
                    shape_name = CLASS_NAMES[mapped_cid]

            if not is_miss and shape_name in self.pushed_counts:
                self.pushed_counts[shape_name] += 1

            counts_snapshot = dict(self.pushed_counts)
            virtual_flag = self.virtual_mode

        cyl_summary = ", ".join(
            f"{k}:{'y' if v else 'n'}"
            for k, v in parsed["cylinders"].items()
        )
        pushed_label = (
            shape_name if shape_name
            else ("Manual" if is_manual else "Unknown")
        )
        id_label = object_id if object_id is not None else "-"
        if is_miss:
            print(
                f"[MISS] {_log_ts()} id={id_label} {cyl_summary} | Missed Cylinder {miss_cylinder} "
                f"-> object discarded | Shape={pushed_label}"
            )
        else:
            print(
                f"[CYLINDER] {_log_ts()} id={id_label} {cyl_summary} | Pushed={pushed_label} | "
                f"Counts: Cube={counts_snapshot['Cube']}, "
                f"Cuboid={counts_snapshot['Cuboid']}, "
                f"Cylinder={counts_snapshot['Cylinder']}"
            )

        if self.on_cylinder_push is not None:
            try:
                self.on_cylinder_push({
                    "cylinders": parsed["cylinders"],
                    "pushed_cylinders": pushed_cylinders,
                    "shape": shape_name,
                    "manual": is_manual,
                    "object_id": object_id,
                    "miss": is_miss,
                    "miss_cylinder": miss_cylinder,
                    "raw": parsed["raw"],
                    "virtual": virtual_flag,
                    "timestamp": time.time(),
                })
            except Exception as callback_err:
                print(f"[CALLBACK ERROR] on_cylinder_push: {callback_err}")

        self._emit_active_objects_update()

    def _handle_object_progress(self, data):
        """Handle an ESP32 'object_progress' JSON line: an object passed a sensor."""
        try:
            object_id = int(data.get("id", 0))
        except (TypeError, ValueError):
            return
        try:
            count = int(data.get("count", 0))
        except (TypeError, ValueError):
            count = 0
        sensor = data.get("sensor")
        class_id_raw = str(data.get("class_id", ""))

        with self.state_lock:
            obj = self.active_objects.get(object_id)
            if obj is None:
                shape_guess = (
                    CLASS_NAMES.get(int(class_id_raw))
                    if class_id_raw in ("0", "1", "2")
                    else "?"
                )
                print(
                    f"[PROGRESS] {_log_ts()} id={object_id} {shape_guess} passed sensor {sensor} "
                    f"-> count={count} (ignored: id not active on Pi)"
                )
                return
            obj["count"] = count
            obj["state"] = "in_transit"
            shape_name = obj["shape"]

        print(
            f"[PROGRESS] {_log_ts()} id={object_id} {shape_name} passed sensor {sensor} -> count={count}"
        )
        self._emit_active_objects_update()

    def _handle_telemetry(self, data):
        speed_pct = float(data.get("speed", 0.0))
        target_pct = int(data.get("target_speed", 0))
        mode = str(data.get("mode", "stopped"))
        running = bool(data.get("running", False))
        speed_ms = pwm_to_ms(speed_pct)
        target_ms = pwm_to_ms(target_pct)
        level = speed_level_from_pwm(target_pct if target_pct > 0 else speed_pct)

        just_started = False
        stopped_now = False
        with self.state_lock:
            was_running = self.system_running
            self.conveyor_speed = speed_pct
            self.target_speed = target_pct
            self.system_mode = mode
            self.system_running = running
            if not running:
                if was_running:
                    stopped_now = True
                self._on_conveyor_stopped_unlocked()
            elif not was_running and running:
                just_started = True
            if level != "stopped":
                self.speed_level = level
            active_level = self.speed_level

        if just_started:
            # Physical START button pressed on the cabinet while an object is under the camera
            self._dispatch_confirmed_waiting_objects_if_any()
        if stopped_now:
            self._emit_active_objects_update()

        if (
            mode != self._last_logged_mode
            or target_pct != self._last_logged_target
        ):
            self._last_logged_mode = mode
            self._last_logged_target = target_pct
            print(
                f"[CONVEYOR] Mode={mode} | Level={active_level.upper()} | "
                f"Speed={speed_ms:.2f} m/s ({speed_pct:.1f}% PWM)"
            )

        if self.on_telemetry is not None:
            try:
                self.on_telemetry({
                    "speed_percent": speed_pct,
                    "target_percent": target_pct,
                    "speed_ms": speed_ms,
                    "target_ms": target_ms,
                    "level": active_level,
                    "mode": mode,
                    "running": running,
                    "virtual": self.virtual_mode,
                    "timestamp": time.time(),
                })
            except Exception as callback_err:
                print(f"[CALLBACK ERROR] on_telemetry: {callback_err}")

    # --------------------------------------------------
    # CONVEYOR STOP / OBJECT REGISTRY HELPERS (lock held)
    # --------------------------------------------------

    def _on_conveyor_stopped_unlocked(self):
        """The ESP32 clears its object list when the belt stops."""
        track_ids = {t["id"] for t in self.tracks if t["confirmed"]}
        for track in self.tracks:
            if track["dispatched"]:
                track["dispatched"] = False
            if track["confirmed"]:
                obj = self.active_objects.get(track["id"])
                if obj is not None:
                    obj["state"] = "confirmed"
                    # Detection confirmation counts as the Sensor 1 pass.
                    obj["count"] = max(0, obj["target_cylinder"] - 1)
        # Objects already on the belt with no matching track are discarded by the ESP32
        for object_id in list(self.active_objects.keys()):
            obj = self.active_objects[object_id]
            if obj["state"] == "in_transit" and object_id not in track_ids:
                del self.active_objects[object_id]

    def _clear_in_transit_objects_unlocked(self):
        for object_id in list(self.active_objects.keys()):
            if self.active_objects[object_id]["state"] == "in_transit":
                del self.active_objects[object_id]

    def _clear_waiting_objects_unlocked(self):
        """Remove confirmed-but-not-dispatched objects (they are still under the camera)."""
        for object_id in list(self.active_objects.keys()):
            if self.active_objects[object_id]["state"] == "confirmed":
                del self.active_objects[object_id]

    # --------------------------------------------------
    # YOLO MULTI-OBJECT TRACKER (INDEPENDENT OF CONVEYOR)
    # Call once per inference frame
    # --------------------------------------------------

    def _create_track_unlocked(self, class_id, confidence, xyxy, now):
        object_id = self._next_object_id
        self._next_object_id += 1
        track = {
            "id": object_id,
            "class_id": class_id,
            "conf": confidence,
            "xyxy": xyxy,
            "first_seen": now,
            "last_seen": now,
            "candidate_class": class_id,
            "candidate_start": now,
            "confirmed": False,
            "sent_class": None,
            "snapshot_url": None,
            "dispatched": False,
        }
        self.tracks.append(track)
        print(f"[TRACK] {_log_ts()} New object id={object_id} candidate={CLASS_NAMES.get(class_id, class_id)}")
        return track

    def _remove_track_unlocked(self, track):
        if track in self.tracks:
            self.tracks.remove(track)
        if track["confirmed"] and not track["dispatched"]:
            self.active_objects.pop(track["id"], None)

    def _reset_tracks_unlocked(self):
        self.tracks = []

    def update_detection(
        self,
        detections,
        confidence=None,
        fps=None,
        inference_ms=None,
        snapshot_fn=None,
    ):
        """
        Process YOLO detections for the current camera frame.
        - Works completely independently of the conveyor (stopped or running).
        - Tracks every object in the frame, assigns sequential IDs (1, 2, 3...) by
          order of appearance and confirms each object after CONFIRM_TIME (0.5 s).
        - On confirmation, the object is added to the active-object registry, its
          snapshot is captured and (if the belt is running) it is dispatched to the
          ESP32 with its ID for countdown-based pushing.
        """
        now = time.monotonic()

        # Normalize input into a list of detection dicts
        if detections is None:
            norm = []
        elif isinstance(detections, dict):
            norm = [detections]
        elif isinstance(detections, (list, tuple)):
            norm = [d for d in detections if isinstance(d, dict)]
        else:
            norm = [{"class_id": detections, "conf": confidence, "xyxy": None}]

        emit_events = []        # list of (stage, track_id, class_id, confidence, snapshot_url)
        to_confirm = []         # list of (track, class_id, confidence)
        metrics_push = False

        with self.state_lock:
            is_running = bool(self.system_running)

            if not self.detection_enabled:
                if self.tracks:
                    self._reset_tracks_unlocked()
                    emit_events.append(("paused", None, None, None, None))
                elif (now - self._last_metrics_push) >= 2.0 and fps is not None:
                    self._last_metrics_push = now
                    emit_events.append(("paused", None, None, None, None))
            else:
                # ---- 1. Associate detections with existing tracks ----
                pairs = []
                for ti, track in enumerate(self.tracks):
                    for di, det in enumerate(norm):
                        score = _match_score(track["xyxy"], det.get("xyxy"))
                        if score > 0.0:
                            pairs.append((score, ti, di))
                pairs.sort(key=lambda p: p[0], reverse=True)

                matched_tracks = set()
                matched_dets = set()
                for score, ti, di in pairs:
                    if ti in matched_tracks or di in matched_dets:
                        continue
                    matched_tracks.add(ti)
                    matched_dets.add(di)
                    track = self.tracks[ti]
                    det = norm[di]
                    det_cid = det.get("class_id")
                    track["xyxy"] = det.get("xyxy")
                    track["conf"] = det.get("conf")
                    track["last_seen"] = now

                    if not isinstance(det_cid, int) or det_cid not in CLASS_NAMES:
                        continue

                    if not track["confirmed"]:
                        # Object still under confirmation: class change restarts the timer
                        if det_cid != track["candidate_class"]:
                            track["candidate_class"] = det_cid
                            track["candidate_start"] = now
                            emit_events.append(("scanning", track["id"], det_cid, track["conf"], None))
                        else:
                            track["class_id"] = det_cid
                            if (now - track["candidate_start"]) >= CONFIRM_TIME:
                                to_confirm.append((track, det_cid, track["conf"]))
                    else:
                        # A dispatched object is already queued on the ESP32: a late
                        # class flip while it leaves the camera must NOT demote and
                        # re-send it, which would create a duplicate queue node with
                        # the same id on the ESP32 and shift all downstream counts.
                        if det_cid != track["sent_class"] and track.get("dispatched"):
                            track["class_id"] = track["sent_class"]
                        elif det_cid != track["sent_class"]:
                            track["class_id"] = det_cid
                            # Object swapped under the camera (e.g. belt stopped, manual test)
                            self._demote_track_unlocked(track, det_cid, now)
                            emit_events.append(("scanning", track["id"], det_cid, track["conf"], None))
                        else:
                            track["class_id"] = det_cid

                # ---- 2. New detections -> new tracks with sequential IDs ----
                for di, det in enumerate(norm):
                    if di in matched_dets:
                        continue
                    det_cid = det.get("class_id")
                    if not isinstance(det_cid, int) or det_cid not in CLASS_NAMES:
                        continue
                    track = self._create_track_unlocked(
                        det_cid, det.get("conf"), det.get("xyxy"), now
                    )
                    emit_events.append(("scanning", track["id"], det_cid, track["conf"], None))

                # ---- 3. Drop tracks that disappeared ----
                for track in list(self.tracks):
                    if (now - track["last_seen"]) >= LOST_TIMEOUT:
                        was_confirmed = track["confirmed"]
                        self._remove_track_unlocked(track)
                        if was_confirmed:
                            print(f"[TRACK] {_log_ts()} Object id={track['id']} left detection zone")
                        if not self.tracks:
                            emit_events.append(("idle", None, None, None, None))

                # ---- 4. Periodic metrics refresh (keeps FPS on web even when idle) ----
                if not emit_events and not to_confirm and (now - self._last_metrics_push) >= 2.0 and fps is not None:
                    self._last_metrics_push = now
                    metrics_push = True
                    if self.tracks:
                        confirmed = [t for t in self.tracks if t["confirmed"]]
                        if confirmed:
                            t = confirmed[-1]
                            emit_events.append((
                                "confirmed", t["id"], t["sent_class"], t["conf"], t["snapshot_url"]
                            ))
                        else:
                            t = self.tracks[-1]
                            emit_events.append((
                                "scanning", t["id"], t["candidate_class"], t["conf"], None
                            ))
                    else:
                        emit_events.append(("idle", None, None, None, None))

        # ---- 5. Emit scanning / idle events ----
        for stage, obj_id, cid, conf, snap_url in emit_events:
            self._last_vision_class = cid
            self._last_vision_conf = conf
            self._last_vision_object_id = obj_id
            self._last_vision_snapshot_url = snap_url
            self._emit_detection(
                stage,
                class_id=cid,
                confidence=conf,
                fps=fps,
                inference_ms=inference_ms,
                conveyor_running=is_running,
                snapshot_url=snap_url,
                object_id=obj_id,
                update_kind="metrics" if (metrics_push and stage != "scanning") else None,
            )

        # ---- 6. Confirm objects whose 1 s timer elapsed ----
        for track, cid, conf in to_confirm:
            confirmed_now = False
            need_belt_send = False
            object_id = track["id"]
            elapsed = now - track["candidate_start"]
            target_cyl = CLASS_TO_CYLINDER[cid]

            with self.state_lock:
                if self.detection_enabled and track in self.tracks and not track["confirmed"]:
                    track["confirmed"] = True
                    track["sent_class"] = cid
                    track["class_id"] = cid
                    track["snapshot_url"] = None
                    track["dispatched"] = False
                    self.active_objects[object_id] = {
                        "id": object_id,
                        "class_id": cid,
                        "shape": CLASS_NAMES[cid],
                        "target_cylinder": target_cyl,
                        # Detection confirmation at Sensor 1 counts as the Sensor 1 pass.
                        "count": max(0, target_cyl - 1),
                        "state": "confirmed",
                        "snapshot_url": None,
                        "created_at": time.time(),
                    }
                    self._last_metrics_push = now
                    is_running = bool(self.system_running)
                    need_belt_send = is_running
                    confirmed_now = True

            if not confirmed_now:
                continue

            if need_belt_send:
                if self.send_object(cid, object_id=object_id):
                    with self.state_lock:
                        if track in self.tracks:
                            track["dispatched"] = True
                        obj = self.active_objects.get(object_id)
                        if obj is not None:
                            obj["state"] = "in_transit"
                    print(
                        f"[CONFIRMED] {_log_ts()} id={object_id} {CLASS_NAMES[cid]} after {elapsed:.2f}s "
                        f"-> Dispatched to Cylinder {target_cyl}"
                    )
                else:
                    print(
                        f"[CONFIRMED] {_log_ts()} id={object_id} {CLASS_NAMES[cid]} after {elapsed:.2f}s "
                        f"(USB pending)"
                    )
            else:
                print(
                    f"[CONFIRMED] {_log_ts()} id={object_id} {CLASS_NAMES[cid]} after {elapsed:.2f}s "
                    f"(Conveyor stopped - live camera recognition active)"
                )

            captured_url = None
            snap_cb = snapshot_fn if snapshot_fn is not None else self.on_snapshot_capture
            if snap_cb is not None:
                try:
                    try:
                        captured_url = snap_cb(cid, CLASS_NAMES.get(cid), conf, object_id, track["xyxy"])
                    except TypeError:
                        captured_url = snap_cb(cid, CLASS_NAMES.get(cid), conf)
                except Exception as snap_err:
                    print(f"[SNAPSHOT ERROR] {snap_err}")
                with self.state_lock:
                    if track in self.tracks and track["confirmed"] and track["sent_class"] == cid:
                        track["snapshot_url"] = captured_url
                    obj = self.active_objects.get(object_id)
                    if obj is not None:
                        obj["snapshot_url"] = captured_url

            self._last_vision_class = cid
            self._last_vision_conf = conf
            self._last_vision_object_id = object_id
            self._last_vision_snapshot_url = captured_url
            self._emit_detection(
                "confirmed",
                class_id=cid,
                confidence=conf,
                fps=fps,
                inference_ms=inference_ms,
                conveyor_running=is_running,
                snapshot_url=captured_url,
                object_id=object_id,
            )

    def _demote_track_unlocked(self, track, new_class_id, now):
        """A confirmed object changed shape under the camera: scan it again."""
        track["confirmed"] = False
        track["sent_class"] = None
        track["snapshot_url"] = None
        track["dispatched"] = False
        track["candidate_class"] = new_class_id
        track["candidate_start"] = now
        self.active_objects.pop(track["id"], None)

    # --------------------------------------------------
    # CLOSE USB
    # --------------------------------------------------

    def close(self):
        self.running = False
        self.virtual_wake_event.set()
        self._close_serial_port()
        print("[ESP32] Closed")
