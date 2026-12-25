import time
from pi_esp32_comm import CLASS_NAMES, CLASS_TO_CYLINDER, PiESP32Comm
from web.server import build_demo_svg_bytes, start_background_web_server

web_ctx = start_background_web_server(port=8080)
save_snapshot_fn = web_ctx.get("save_snapshot")
on_detection_fn = web_ctx.get("on_detection")

esp32 = PiESP32Comm(
    on_cylinder_push=web_ctx["on_cylinder_push"],
    on_telemetry=web_ctx["on_telemetry"],
    on_detection=on_detection_fn,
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


def send_detected_object(cid):
    """Mimic one confirmed object from the AI tracker (sequential ID + countdown)."""
    shape_name = CLASS_NAMES[cid]
    target_cyl = CLASS_TO_CYLINDER[cid]
    with esp32.state_lock:
        object_id = esp32._next_object_id
        esp32._next_object_id += 1

    t_str = time.strftime("%H:%M:%S")
    snap_url = None
    if save_snapshot_fn is not None:
        saved = save_snapshot_fn(
            build_demo_svg_bytes(shape_name, 0.98, t_str),
            shape_name,
            ext=".svg",
        )
        if saved:
            snap_url = saved["url"]
            print(f"[SNAPSHOT] {saved['filename']} ({saved['count']}/{saved['max']})")

    with esp32.state_lock:
        esp32.active_objects[object_id] = {
            "id": object_id,
            "class_id": cid,
            "shape": shape_name,
            "target_cylinder": target_cyl,
            # Detection confirmation counts as the Sensor 1 pass.
            "count": max(0, target_cyl - 1),
            "state": "confirmed",
            "snapshot_url": snap_url,
            "created_at": time.time(),
        }

    if on_detection_fn is not None:
        on_detection_fn({
            "stage": "confirmed",
            "class_id": cid,
            "shape": shape_name,
            "target_cylinder": target_cyl,
            "confidence": 0.98,
            "conveyor_running": esp32.system_running,
            "snapshot_url": snap_url,
            "object_id": object_id,
            "active_objects": esp32._active_objects_snapshot(),
            "timestamp": time.time(),
        })
    esp32.send_object(cid, object_id=object_id)


try:

    while True:

        print("\n--- MENU TEST ---")
        print("0: Cuboid   (Cylinder 3, count = 2)")
        print("1: Cube     (Cylinder 1, count = 0, push at Sensor 1)")
        print("2: Cylinder (Cylinder 2, count = 1)")
        print("s: Slow     (30% PWM ~ 0.06 m/s)")
        print("m: Medium   (60% PWM ~ 0.12 m/s)")
        print("f: Fast     (90% PWM ~ 0.18 m/s)")
        print("r: Run conveyor")
        print("p: Stop conveyor")
        print("d: Toggle detection (enable/pause)")
        print("q: Quit")

        choice = input("Command: ").strip().lower()

        if choice == "q":
            break
        elif choice in ("0", "1", "2"):
            send_detected_object(int(choice))
        elif choice == "s":
            esp32.send_speed_level("slow")
        elif choice == "m":
            esp32.send_speed_level("medium")
        elif choice == "f":
            esp32.send_speed_level("fast")
        elif choice == "r":
            esp32.send_running_state(True)
        elif choice == "p":
            esp32.send_running_state(False)
        elif choice == "d":
            esp32.set_detection_enabled(not esp32.is_detection_enabled())
        else:
            print("Invalid input")

finally:

    web_ctx["set_esp32_connected"](False)
    if web_ctx["server"] is not None:
        web_ctx["server"].shutdown()
    esp32.close()
