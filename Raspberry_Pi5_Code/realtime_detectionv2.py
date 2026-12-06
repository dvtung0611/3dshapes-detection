import os
import cv2
import time
import threading
from picamera2 import Picamera2
from libcamera import controls
import libcamera
from ultralytics import YOLO

from pi_esp32_comm import PiESP32Comm
from web.server import start_background_web_server


# ==========================================
# 1. CONFIGURATION
# ==========================================

MODEL_PATH = "best_ncnn_model"
WEB_PORT = 8080

CONF_THRESHOLD = 0.25
MAX_DETECTIONS = 10

CAMERA_WIDTH = 640
CAMERA_HEIGHT = 480

SHOW_MASKS = False
SHOW_LABELS = True
SHOW_CONFIDENCE = True
SNAPSHOT_JPEG_QUALITY = 85
SHOW_GUI = os.name == "nt" or bool(
    os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")
)

# Hạn chế số luồng OpenCV để nhường tài nguyên CPU/GIL cho NCNN & Web Server thời gian thực
try:
    cv2.setNumThreads(2)
except Exception:
    pass


# ==========================================
# 2. LOAD MODEL
# ==========================================

print("Loading NCNN model...")

model = YOLO(MODEL_PATH)

print("Model loaded!")
print("Classes:", model.names)


# ==========================================
# 3. INITIALIZE CAMERA
# ==========================================

picam2 = Picamera2()

config = picam2.create_preview_configuration(
    main={
        "size": (CAMERA_WIDTH, CAMERA_HEIGHT),
        "format": "RGB888"
    },
    transform=libcamera.Transform(
        hflip=True,
        vflip=True
    ),
    buffer_count=4,
    queue=False
)

picam2.configure(config)
picam2.start()

picam2.set_controls({
    "AfMode": controls.AfModeEnum.Continuous
})

time.sleep(1.2)

print("Camera started!")


# ==========================================
# 3.5 INITIALIZE WEB SERVER & ESP32 COMM
# ==========================================

web_ctx = start_background_web_server(port=WEB_PORT)
save_snapshot_fn = web_ctx.get("save_snapshot")

esp32 = PiESP32Comm(
    on_cylinder_push=web_ctx["on_cylinder_push"],
    on_telemetry=web_ctx["on_telemetry"],
    on_detection=web_ctx.get("on_detection"),
    on_connection_change=web_ctx["set_esp32_connected"],
)
web_ctx["set_speed_handler"](esp32.send_speed)
web_ctx["set_conveyor_handler"](esp32.send_running_state)
web_ctx["set_detection_handler"](esp32.set_detection_enabled)
web_ctx["set_reset_handler"](esp32.reset_pushed_counts)
web_ctx["set_esp32_connected"](
    esp32.virtual_mode or esp32.ser is not None,
    virtual=esp32.virtual_mode,
)

print("ESP32 communication & Web Dashboard ready!")


# ==========================================
# 4. CAMERA CAPTURE THREAD (EVENT-DRIVEN)
# ==========================================

latest_frame = None
latest_frame_seq = 0

frame_cond = threading.Condition()
stop_event = threading.Event()


def camera_capture():

    global latest_frame, latest_frame_seq

    while not stop_event.is_set():

        try:

            frame = picam2.capture_array()

            with frame_cond:
                latest_frame = frame
                latest_frame_seq += 1
                frame_cond.notify_all()

        except Exception as e:

            print("Camera error:", e)
            time.sleep(0.01)


capture_thread = threading.Thread(
    target=camera_capture,
    daemon=True
)

capture_thread.start()


# ==========================================
# 5. WAIT FOR CAMERA
# ==========================================

with frame_cond:
    frame_cond.wait_for(lambda: latest_frame is not None or stop_event.is_set(), timeout=5.0)
    warmup_frame = latest_frame.copy() if latest_frame is not None else None


# ==========================================
# 6. MODEL WARM-UP
# ==========================================

print("Warming up model...")

if warmup_frame is not None:
    model.predict(
        source=warmup_frame,
        conf=CONF_THRESHOLD,
        device="cpu",
        verbose=False,
        max_det=MAX_DETECTIONS
    )

print("Warm-up completed!")
if SHOW_GUI:
    print("Press Q to quit.")
else:
    print("[HEADLESS] No GUI display detected (SSH mode). Press Ctrl+C to quit.")


# ==========================================
# 7. REAL-TIME INFERENCE
# ==========================================

fps_counter = 0
fps_start = time.perf_counter()

display_fps = 0.0
inference_ms = 0.0
processed_seq = 0


try:

    while not stop_event.is_set():

        # ----------------------------------
        # Wait for a genuinely NEW camera frame (prevents 100% CPU duplicate spin & frees GIL for Web)
        # ----------------------------------

        with frame_cond:
            if latest_frame_seq == processed_seq:
                frame_cond.wait(timeout=0.04)
            if latest_frame is None or latest_frame_seq == processed_seq:
                continue
            frame = latest_frame
            processed_seq = latest_frame_seq


        # ----------------------------------
        # Check if AI recognition is paused from Web Dashboard
        # (Conveyor belt continues running normally)
        # ----------------------------------

        if not esp32.is_detection_enabled():

            if SHOW_GUI:

                paused_frame = frame.copy()

                cv2.putText(
                    paused_frame,
                    "DETECTION PAUSED (Conveyor still running)",
                    (10, 32),
                    cv2.FONT_HERSHEY_SIMPLEX,
                    0.65,
                    (0, 180, 255),
                    2
                )

                cv2.imshow(
                    "3D Shapes Detection",
                    paused_frame
                )

                key = cv2.waitKey(30) & 0xFF

                if key == ord("q"):
                    break

            else:

                time.sleep(0.04)

            fps_counter = 0
            fps_start = time.perf_counter()
            continue


        # ----------------------------------
        # YOLO inference
        # ----------------------------------

        t0 = time.perf_counter()

        results = model.predict(
            source=frame,
            conf=CONF_THRESHOLD,
            device="cpu",
            verbose=False,
            max_det=MAX_DETECTIONS
        )

        t1 = time.perf_counter()

        inference_ms = (t1 - t0) * 1000


        # ----------------------------------
        # FPS calculation
        # ----------------------------------

        fps_counter += 1

        elapsed = time.perf_counter() - fps_start

        if elapsed >= 1.0:

            display_fps = fps_counter / elapsed

            fps_counter = 0
            fps_start = time.perf_counter()


        # ----------------------------------
        # DETECTION -> ESP32 & WEB DASHBOARD
        # ----------------------------------

        class_id = None
        confidence = None
        best_box_idx = None

        if (
            results[0].boxes is not None
            and len(results[0].boxes) > 0
        ):

            boxes = results[0].boxes

            # Select detection with highest confidence
            best_idx = int(boxes.conf.argmax().item())

            best_conf = float(boxes.conf[best_idx].item())

            if best_conf >= CONF_THRESHOLD:

                class_id = int(
                    boxes.cls[best_idx].item()
                )
                confidence = best_conf
                best_box_idx = best_idx

        # Update communication state machine & push instant AI vision + object snapshot to Web
        cached_annotated = [None]

        def capture_confirmed_snapshot(_cid, shape_name, conf_val):
            if save_snapshot_fn is None:
                return None
            target_result = results[0]
            if best_box_idx is not None:
                try:
                    target_result = results[0][best_box_idx]
                except Exception:
                    target_result = results[0]

            annotated_snap = target_result.plot(
                boxes=True,
                masks=SHOW_MASKS,
                labels=SHOW_LABELS,
                conf=SHOW_CONFIDENCE,
                line_width=2,
            )
            cached_annotated[0] = annotated_snap

            snap_vis = annotated_snap.copy()
            h_img, w_img = snap_vis.shape[:2]
            conf_pct = int(round(float(conf_val or 0.0) * 100))
            stamp_text = f"{shape_name or 'Object'} ({conf_pct}%) | {time.strftime('%d/%m/%Y %H:%M:%S')}"
            overlay = snap_vis.copy()
            cv2.rectangle(overlay, (0, max(0, h_img - 28)), (w_img, h_img), (15, 23, 42), -1)
            cv2.addWeighted(overlay, 0.68, snap_vis, 0.32, 0, snap_vis)
            cv2.putText(
                snap_vis,
                stamp_text,
                (10, h_img - 8),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.48,
                (248, 250, 252),
                1,
                cv2.LINE_AA,
            )

            ok_jpg, jpg_buf = cv2.imencode(
                ".jpg",
                snap_vis,
                [int(cv2.IMWRITE_JPEG_QUALITY), SNAPSHOT_JPEG_QUALITY],
            )
            if not ok_jpg:
                return None
            saved = save_snapshot_fn(jpg_buf.tobytes(), shape_name or "Object", ext=".jpg")
            if not saved:
                return None
            print(
                f"[SNAPSHOT] {saved['filename']} -> Web "
                f"(Saved: {saved['count']}/{saved['max']})"
            )
            return saved["url"]

        esp32.update_detection(
            class_id,
            confidence=confidence,
            fps=display_fps if display_fps > 0 else None,
            inference_ms=inference_ms,
            snapshot_fn=capture_confirmed_snapshot,
        )

        # Tiny cooperative yield so WebSocket / HTTP threads never wait on GIL
        time.sleep(0.001)


        # ----------------------------------
        # Render & Display (when GUI available)
        # ----------------------------------

        if SHOW_GUI:

            annotated_frame = (
                cached_annotated[0].copy()
                if cached_annotated[0] is not None
                else results[0].plot(
                    boxes=True,
                    masks=SHOW_MASKS,
                    labels=SHOW_LABELS,
                    conf=SHOW_CONFIDENCE,
                    line_width=1,
                )
            )

            cv2.putText(
                annotated_frame,
                f"FPS: {display_fps:.1f}",
                (10, 30),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.7,
                (0, 255, 0),
                2
            )

            cv2.putText(
                annotated_frame,
                f"Inference: {inference_ms:.1f} ms",
                (10, 60),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.6,
                (0, 255, 255),
                2
            )

            cv2.imshow(
                "3D Shapes Detection",
                annotated_frame
            )

            key = cv2.waitKey(1) & 0xFF

            if key == ord("q"):
                break


except KeyboardInterrupt:

    print("\nInterrupted by user.")


# ==========================================
# 8. CLEANUP
# ==========================================

finally:

    print("Stopping program...")

    stop_event.set()
    with frame_cond:
        frame_cond.notify_all()

    capture_thread.join(timeout=2)

    picam2.stop()

    web_ctx["set_esp32_connected"](False)
    if web_ctx.get("stop_tunnel") is not None:
        web_ctx["stop_tunnel"]()
    if web_ctx["server"] is not None:
        web_ctx["server"].shutdown()

    esp32.close()

    if SHOW_GUI:
        cv2.destroyAllWindows()

    print("Program terminated.")
