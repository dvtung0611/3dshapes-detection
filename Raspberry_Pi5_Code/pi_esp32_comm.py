# pi_esp32_comm.py

import json
import time
import threading

try:
    import serial
    from serial.tools import list_ports
except ImportError:
    serial = None
    list_ports = None


# ==================================================
# CONFIGURATION
# ==================================================

BAUDRATE = 115200

CONFIRM_TIME = 0.35      # Object stable for 0.35 s -> faster confirmation while filtering noise
LOST_TIMEOUT = 0.20      # Object absent for 0.20 s => new object allowed

CLASS_NAMES = {
    0: "Cuboid",
    1: "Cube",
    2: "Cylinder",
}

# Fixed cylinder assignment matching ESP32 firmware:
#   Xilanh 1 -> Cuboid   (class_id 0)
#   Xilanh 2 -> Cube     (class_id 1)
#   Xilanh 3 -> Cylinder (class_id 2)
FIXED_CYLINDER_TO_CLASS = {
    1: 0,
    2: 1,
    3: 2,
}

# 3 Conveyor Speed Presets (% PWM)
SPEED_PRESETS = {
    "slow": 50,
    "medium": 65,
    "fast": 80,
}

# Vận tốc dài của băng tải (m/s) tương ứng tại 100% PWM.
# Với 0.20 m/s @ 100% PWM:
#   - Slow   (50% PWM) = 0.10 m/s
#   - Medium (65% PWM) = 0.13 m/s
#   - Fast   (80% PWM) = 0.16 m/s
# (Có thể chỉnh hằng số này theo thực tế đo trên băng tải)
MAX_SPEED_AT_100_PWM_MS = 0.20

# Thời gian trễ mô phỏng vật đi từ camera tới xilanh khi test không có ESP32 (giây)
VIRTUAL_PUSH_DELAY_SEC = 0.55


def pwm_to_ms(pwm_percent):
    """Quy đổi từ % PWM (0..100) sang vận tốc m/s."""
    return round((max(0.0, float(pwm_percent)) / 100.0) * MAX_SPEED_AT_100_PWM_MS, 3)


def speed_level_from_pwm(pwm_percent):
    """Xác định tên mức tốc độ (slow / medium / fast / stopped) từ % PWM."""
    pct = float(pwm_percent)
    if pct <= 0.5:
        return "stopped"
    # Chọn mức gần nhất trong 3 mức 50%, 65%, 80%
    closest = min(SPEED_PRESETS.items(), key=lambda kv: abs(pct - kv[1]))
    return closest[0]


# ==================================================
# USB PORT DETECTION
# ==================================================

def find_esp32_port():

    if list_ports is None:
        return None

    ports = list_ports.comports()

    for port in ports:
        # ESP32-S3 native USB CDC commonly appears as ttyACM on Raspberry Pi
        if "ttyACM" in port.device:
            return port.device

    # Fallback: ttyUSB (some boards use USB-UART bridge)
    for port in ports:
        if "ttyUSB" in port.device:
            return port.device

    # Fallback for Windows/macOS testing (Espressif USB VID 0x303A)
    for port in ports:
        if getattr(port, "vid", None) == 0x303A:
            return port.device

    return None


# ==================================================
# HELPER: PARSE CYLINDER PUSH FEEDBACK
# ==================================================

def parse_cylinder_feedback(line):
    """
    Parse ESP32 cylinder push feedback line, e.g.:
      "xilanh1:y, xilanh2:n, xilanh3:n, class_id:0"
      "xilanh1:n, xilanh2:y, xilanh3:n"
    Returns dict or None if line is not a cylinder feedback message.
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

    pushed_numbers = [
        idx for idx, name in enumerate(("xilanh1", "xilanh2", "xilanh3"), start=1)
        if cylinders[name]
    ]

    return {
        "cylinders": cylinders,
        "pushed_cylinders": pushed_numbers,
        "class_id_raw": class_id_raw,
        "raw": line,
    }


# ==================================================
# PI <-> ESP32 COMMUNICATION (USB OR VIRTUAL MODE)
# ==================================================

class PiESP32Comm:

    def __init__(
        self,
        port=None,
        on_cylinder_push=None,
        on_telemetry=None,
        on_detection=None,
        allow_virtual=True,
    ):
        self.on_cylinder_push = on_cylinder_push
        self.on_telemetry = on_telemetry
        self.on_detection = on_detection

        if port is None:
            port = find_esp32_port()

        self.virtual_mode = False
        self.ser = None
        self.port = port

        if port is None or serial is None:
            if not allow_virtual:
                raise RuntimeError(
                    "ESP32 USB serial port not found. "
                    "Check USB cable and ESP32 port."
                )
            self.virtual_mode = True
            self.port = "VIRTUAL_ESP32"
        else:
            try:
                self.ser = serial.Serial(
                    port=self.port,
                    baudrate=BAUDRATE,
                    timeout=0.02,
                    write_timeout=0.3,
                )
                # Short settle time for ESP32 USB CDC without blocking startup too long
                time.sleep(0.5)
                try:
                    self.ser.reset_input_buffer()
                except Exception:
                    pass
            except Exception as err:
                if not allow_virtual:
                    raise
                print(f"[WARN] Could not open {self.port} ({err}). Falling back to Virtual ESP32.")
                self.virtual_mode = True
                self.port = "VIRTUAL_ESP32"

        self.tx_lock = threading.Lock()
        self.state_lock = threading.RLock()
        self.virtual_wake_event = threading.Event()

        # Detection state
        self.detection_enabled = True
        self.candidate_class = None
        self.candidate_start = None
        self.object_confirmed = False
        self.sent_class = None
        self.lost_start = None
        self._last_metrics_push = 0.0
        self._last_vision_stage = "idle"

        # Pushed object counters & conveyor telemetry state
        self.pushed_counts = {
            "Cuboid": 0,
            "Cube": 0,
            "Cylinder": 0,
        }
        self.cylinder_to_class = dict(FIXED_CYLINDER_TO_CLASS)

        # Default preset: Medium (65% PWM)
        self.conveyor_speed = float(SPEED_PRESETS["medium"]) if self.virtual_mode else 0.0
        self.target_speed = SPEED_PRESETS["medium"]
        self.speed_level = "medium"
        self.system_mode = "automatic" if self.virtual_mode else "stopped"
        self.system_running = True if self.virtual_mode else False
        self._last_logged_mode = None
        self._last_logged_target = None

        self.running = True

        if self.virtual_mode:
            print(
                "[VIRTUAL ESP32] Không cắm ESP32 -> Tự động bật chế độ Giả lập ESP32 "
                "(Test Camera & Web tại nhà)."
            )
            self.rx_thread = threading.Thread(
                target=self._virtual_telemetry_loop,
                daemon=True,
            )
        else:
            print(f"[USB] Connected to ESP32 on {self.port}")
            self.rx_thread = threading.Thread(
                target=self._receive_loop,
                daemon=True,
            )

        self.rx_thread.start()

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
    ):
        self._last_vision_stage = stage
        if self.on_detection is None:
            return
        shape_name = CLASS_NAMES.get(class_id) if class_id in CLASS_NAMES else None
        target_cyl = (class_id + 1) if class_id in CLASS_NAMES else None
        payload = {
            "stage": stage,
            "class_id": class_id,
            "shape": shape_name,
            "target_cylinder": target_cyl,
            "confidence": round(float(confidence), 3) if confidence is not None else None,
            "fps": round(float(fps), 1) if fps is not None else None,
            "inference_ms": round(float(inference_ms), 1) if inference_ms is not None else None,
            "timestamp": time.time(),
        }
        try:
            self.on_detection(payload)
        except Exception as callback_err:
            print(f"[CALLBACK ERROR] on_detection: {callback_err}")

    # --------------------------------------------------
    # VIRTUAL ESP32 LOOP (FOR HOME TESTING WITHOUT ESP32)
    # --------------------------------------------------

    def _virtual_telemetry_loop(self):
        """Mô phỏng mượt tốc độ băng tải & gửi telemetry tức thì khi có thay đổi."""
        while self.running:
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

    def _simulate_virtual_push(self, class_id):
        """Mô phỏng xilanh đẩy vật sau khi Camera xác nhận vật thể (chế độ không ESP32)."""
        time.sleep(VIRTUAL_PUSH_DELAY_SEC)
        with self.state_lock:
            can_push = self.running and self.system_running
        if not can_push:
            return
        cyl_num = class_id + 1
        raw_line = (
            f"xilanh1:{'y' if cyl_num == 1 else 'n'}, "
            f"xilanh2:{'y' if cyl_num == 2 else 'n'}, "
            f"xilanh3:{'y' if cyl_num == 3 else 'n'}, "
            f"class_id:{class_id}"
        )
        parsed = parse_cylinder_feedback(raw_line)
        if parsed is not None:
            self._handle_cylinder_feedback(parsed)

    # --------------------------------------------------
    # LOW-LEVEL JSON SENDER
    # --------------------------------------------------

    def _send_json_command(self, payload):

        if self.virtual_mode or self.ser is None:
            return True

        message = json.dumps(
            payload,
            separators=(",", ":")
        ) + "\n"

        try:
            with self.tx_lock:
                self.ser.write(message.encode("utf-8"))
                self.ser.flush()
            return True
        except Exception as error:
            print(f"[USB TX ERROR] {error}")
            return False

    def _send_json_command_async(self, payload, log_msg=None):
        """Gửi lệnh USB trên luồng riêng nếu cần phản hồi API tức thì không chờ I/O."""
        if self.virtual_mode or self.ser is None:
            return True

        def _worker():
            if self._send_json_command(payload) and log_msg:
                print(log_msg)

        threading.Thread(target=_worker, daemon=True).start()
        return True

    # --------------------------------------------------
    # SEND OBJECT CLASS & CONVEYOR COMMANDS
    # --------------------------------------------------

    def send_object(self, class_id):

        if class_id not in CLASS_NAMES:
            print(f"[ERROR] Invalid class ID: {class_id}")
            return False

        with self.state_lock:
            if not self.detection_enabled:
                return False
            if not self.system_running:
                return False

        if self.virtual_mode:
            print(
                f"[VIRTUAL TX] {CLASS_NAMES[class_id]} "
                f"| class_id={class_id} -> Giả lập Xilanh {class_id + 1} đẩy vật"
            )
            threading.Thread(
                target=self._simulate_virtual_push,
                args=(class_id,),
                daemon=True,
            ).start()
            return True

        payload = {
            "event": "new_object",
            "class_id": str(class_id),
        }

        if self._send_json_command(payload):
            print(
                f"[TX] {CLASS_NAMES[class_id]} "
                f"| class_id={class_id} -> Xilanh {class_id + 1}"
            )
            return True

        return False

    def send_speed_level(self, level):
        """
        Chỉnh tốc độ băng tải theo 3 mức:
          - 'slow'   -> 50% PWM (0.10 m/s)
          - 'medium' -> 65% PWM (0.13 m/s)
          - 'fast'   -> 80% PWM (0.16 m/s)
        """
        lvl = str(level).strip().lower()
        if lvl not in SPEED_PRESETS:
            print(f"[ERROR] Invalid speed level: {level} (expected slow, medium, fast)")
            return False

        pwm_val = SPEED_PRESETS[lvl]

        with self.state_lock:
            self.speed_level = lvl
            self.target_speed = pwm_val

        if self.virtual_mode:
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
        """Hỗ trợ truyền tên mức ('slow'/'medium'/'fast') hoặc số % PWM (50/65/80)."""
        if isinstance(speed_or_level, str) and speed_or_level.strip().lower() in SPEED_PRESETS:
            return self.send_speed_level(speed_or_level)

        pct = float(speed_or_level)
        lvl = speed_level_from_pwm(pct)
        if lvl == "stopped":
            return self.send_running_state(False)
        return self.send_speed_level(lvl)

    def send_running_state(self, running):
        """Gửi lệnh chạy/dừng băng tải từ xa xuống ESP32 (hoặc chế độ giả lập) không gây trễ HTTP."""
        run_bool = bool(running)
        emit_idle = False

        with self.state_lock:
            self.system_running = run_bool
            self.system_mode = "automatic" if run_bool else "stopped"
            if not run_bool:
                if (
                    self.candidate_class is not None
                    or self.object_confirmed
                    or self._last_vision_stage not in ("idle", "paused")
                ):
                    emit_idle = True
                self._reset_detection_unlocked()

        if emit_idle:
            self._emit_detection("idle" if self.detection_enabled else "paused")

        if self.virtual_mode:
            self.virtual_wake_event.set()
            print(f"[VIRTUAL STATE] Conveyor running = {run_bool}")
            return True

        payload = {
            "event": "set_state",
            "running": run_bool,
        }
        return self._send_json_command_async(
            payload,
            log_msg=f"[TX] Set conveyor running = {run_bool}",
        )

    def set_detection_enabled(self, enabled):
        """Bật / dừng nhận diện AI mà không ảnh hưởng tới trạng thái chạy của băng tải."""
        en_bool = bool(enabled)
        with self.state_lock:
            self.detection_enabled = en_bool
            self._reset_detection_unlocked()
        status_label = "ENABLED" if en_bool else "PAUSED (Conveyor unaffected)"
        print(f"[DETECT] Object recognition = {status_label}")
        self._emit_detection("idle" if en_bool else "paused")
        return True

    def is_detection_enabled(self):
        with self.state_lock:
            return self.detection_enabled

    def reset_pushed_counts(self):
        with self.state_lock:
            for key in self.pushed_counts:
                self.pushed_counts[key] = 0
        print("[COUNTS] Reset pushed object counters to 0")
        return True

    # --------------------------------------------------
    # HANDLE CYLINDER FEEDBACK & TELEMETRY
    # --------------------------------------------------

    def _handle_cylinder_feedback(self, parsed):

        pushed_cylinders = parsed["pushed_cylinders"]
        class_id_raw = parsed["class_id_raw"]
        shape_name = None
        is_manual = class_id_raw == "manual"

        with self.state_lock:
            if class_id_raw in ("0", "1", "2"):
                cid = int(class_id_raw)
                shape_name = CLASS_NAMES[cid]
            elif not is_manual and pushed_cylinders:
                mapped_cid = self.cylinder_to_class.get(pushed_cylinders[0])
                if mapped_cid in CLASS_NAMES:
                    shape_name = CLASS_NAMES[mapped_cid]

            if shape_name in self.pushed_counts:
                self.pushed_counts[shape_name] += 1

            counts_snapshot = dict(self.pushed_counts)

        cyl_summary = ", ".join(
            f"{k}:{'y' if v else 'n'}"
            for k, v in parsed["cylinders"].items()
        )
        pushed_label = (
            shape_name if shape_name
            else ("Manual" if is_manual else "Unknown")
        )
        print(
            f"[XILANH] {cyl_summary} | Pushed={pushed_label} | "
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
                    "raw": parsed["raw"],
                    "virtual": self.virtual_mode,
                    "timestamp": time.time(),
                })
            except Exception as callback_err:
                print(f"[CALLBACK ERROR] on_cylinder_push: {callback_err}")

    def _handle_telemetry(self, data):

        speed_pct = float(data.get("speed", 0.0))
        target_pct = int(data.get("target_speed", 0))
        mode = str(data.get("mode", "stopped"))
        running = bool(data.get("running", False))
        speed_ms = pwm_to_ms(speed_pct)
        target_ms = pwm_to_ms(target_pct)
        level = speed_level_from_pwm(target_pct if target_pct > 0 else speed_pct)

        with self.state_lock:
            self.conveyor_speed = speed_pct
            self.target_speed = target_pct
            self.system_mode = mode
            self.system_running = running
            if level != "stopped":
                self.speed_level = level
            active_level = self.speed_level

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
    # RECEIVE ESP32 RESPONSE (HARDWARE USB MODE)
    # --------------------------------------------------

    def _receive_loop(self):

        while self.running:

            try:

                line = self.ser.readline()

                if not line:
                    continue

                response = line.decode(
                    "utf-8",
                    errors="ignore"
                ).strip()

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
                    else:
                        print(f"[ESP32 RX] {data}")
                except json.JSONDecodeError:
                    print(f"[ESP32 RX] {response}")

            except Exception as error:

                print(f"[USB RX ERROR] {error}")
                time.sleep(0.1)

    # --------------------------------------------------
    # YOLO DETECTION STATE MACHINE
    # Call once per inference frame
    # --------------------------------------------------

    def update_detection(self, class_id, confidence=None, fps=None, inference_ms=None):

        emit_stage = None
        emit_cid = None
        should_confirm = False
        elapsed = 0.0
        now = time.monotonic()

        with self.state_lock:
            if not self.detection_enabled:
                if (
                    self.candidate_class is not None
                    or self.object_confirmed
                    or self.lost_start is not None
                ):
                    self._reset_detection_unlocked()
                    emit_stage = "paused"
            elif not self.system_running:
                # Even when conveyor is stopped, if camera sees an object or clears,
                # keep state machine clean without firing cylinders
                if (
                    self.candidate_class is not None
                    or self.object_confirmed
                    or self.lost_start is not None
                ):
                    self._reset_detection_unlocked()
                    emit_stage = "idle"
                elif (now - self._last_metrics_push) >= 2.0 and fps is not None:
                    self._last_metrics_push = now
                    emit_stage = "idle"
            else:
                if class_id is None:
                    if self.object_confirmed:
                        if self.lost_start is None:
                            self.lost_start = now
                        if now - self.lost_start >= LOST_TIMEOUT:
                            self._reset_object()
                            emit_stage = "idle"
                    elif self.candidate_class is not None:
                        self.candidate_class = None
                        self.candidate_start = None
                        emit_stage = "idle"
                    elif (now - self._last_metrics_push) >= 2.0 and fps is not None:
                        self._last_metrics_push = now
                        emit_stage = "idle"
                elif class_id in CLASS_NAMES:
                    self.lost_start = None
                    if not self.object_confirmed:
                        if class_id != self.candidate_class:
                            self.candidate_class = class_id
                            self.candidate_start = now
                            emit_stage = "scanning"
                            emit_cid = class_id
                            print(f"[DETECT] Candidate: {CLASS_NAMES[class_id]}")
                        else:
                            elapsed = now - self.candidate_start
                            should_confirm = elapsed >= CONFIRM_TIME

        if emit_stage is not None:
            self._emit_detection(
                emit_stage,
                class_id=emit_cid,
                confidence=confidence,
                fps=fps,
                inference_ms=inference_ms,
            )
            return

        if should_confirm and self.send_object(class_id):
            confirmed_now = False
            with self.state_lock:
                if self.detection_enabled and self.system_running and not self.object_confirmed:
                    self.object_confirmed = True
                    self.sent_class = class_id
                    self._last_metrics_push = now
                    confirmed_now = True
                    print(
                        f"[CONFIRMED] "
                        f"{CLASS_NAMES[class_id]} "
                        f"after {elapsed:.2f}s"
                    )
            if confirmed_now:
                self._emit_detection(
                    "confirmed",
                    class_id=class_id,
                    confidence=confidence,
                    fps=fps,
                    inference_ms=inference_ms,
                )

    # --------------------------------------------------
    # RESET AFTER OBJECT LEAVES CAMERA
    # --------------------------------------------------

    def _reset_detection_unlocked(self):
        self.candidate_class = None
        self.candidate_start = None
        self.object_confirmed = False
        self.sent_class = None
        self.lost_start = None

    def _reset_object(self):

        print("[RESET] Previous object left detection zone")
        self._reset_detection_unlocked()

    # --------------------------------------------------
    # CLOSE USB
    # --------------------------------------------------

    def close(self):

        self.running = False
        self.virtual_wake_event.set()

        if self.ser is not None and self.ser.is_open:
            self.ser.close()

        print("[ESP32] Closed")
