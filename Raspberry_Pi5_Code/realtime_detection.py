
import cv2
import time
import threading
from picamera2 import Picamera2
from libcamera import controls
import libcamera
from ultralytics import YOLO


# ==========================================
# 1. CONFIGURATION
# ==========================================

MODEL_PATH = "best_ncnn_model"

CONF_THRESHOLD = 0.25
MAX_DETECTIONS = 10

CAMERA_WIDTH = 640
CAMERA_HEIGHT = 480

# False: prioritize FPS
# True: display segmentation masks
SHOW_MASKS = False

SHOW_LABELS = True
SHOW_CONFIDENCE = True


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

time.sleep(2)

print("Camera started!")


# ==========================================
# 4. CAMERA CAPTURE THREAD
# ==========================================

latest_frame = None
frame_lock = threading.Lock()
stop_event = threading.Event()


# def camera_capture():
#
#    global latest_frame
#
#    while not stop_event.is_set():
#
#        frame = picam2.capture_array()
#
#        with frame_lock:
#            latest_frame = frame


def camera_capture():

    global latest_frame

    while not stop_event.is_set():

        try:
            frame = picam2.capture_array()

            with frame_lock:
                latest_frame = frame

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

while True:

    with frame_lock:
        ready = latest_frame is not None

    if ready:
        break

    time.sleep(0.01)


# ==========================================
# 6. MODEL WARM-UP
# ==========================================

print("Warming up model...")

with frame_lock:
    warmup_frame = latest_frame.copy()

model.predict(
    source=warmup_frame,
    conf=CONF_THRESHOLD,
    device="cpu",
    verbose=False,
    max_det=MAX_DETECTIONS
)

print("Warm-up completed!")
print("Press Q to quit.")


# ==========================================
# 7. REAL-TIME INFERENCE
# ==========================================

fps_counter = 0
fps_start = time.perf_counter()
display_fps = 0.0

inference_ms = 0.0

try:

    while True:

        # Get latest camera frame
        with frame_lock:

            if latest_frame is None:
                continue

            frame = latest_frame

        # YOLO inference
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

        # Render result
        annotated_frame = results[0].plot(
            boxes=True,
            masks=SHOW_MASKS,
            labels=SHOW_LABELS,
            conf=SHOW_CONFIDENCE,
            line_width=1
        )

        # FPS calculation
        fps_counter += 1
        elapsed = time.perf_counter() - fps_start

        if elapsed >= 1.0:

            display_fps = fps_counter / elapsed

            fps_counter = 0
            fps_start = time.perf_counter()

        # Display statistics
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


finally:

    stop_event.set()

    capture_thread.join(timeout=2)

    picam2.stop()
    cv2.destroyAllWindows()

    print("Program terminated.")
