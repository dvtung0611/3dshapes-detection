
from ultralytics import YOLO
from pathlib import Path
import time

MODEL_PATH = "best_ncnn_model"
IMAGE_DIR = Path("test_images")

model = YOLO(MODEL_PATH)

image_paths = list(IMAGE_DIR.glob("*.jpg"))

if not image_paths:
    raise FileNotFoundError("No JPG images found!")

for image_path in image_paths:
    print(f"\nProcessing: {image_path.name}")

    start = time.perf_counter()

    results = model.predict(
        source=str(image_path),
        imgsz=512,
        conf=0.25,
        device="cpu",
        verbose=False,
        save=True
    )

    elapsed = time.perf_counter() - start

    for result in results:
        for box in result.boxes:
            class_id = int(box.cls[0])
            confidence = float(box.conf[0])

            print(
                f"{result.names[class_id]}: "
                f"{confidence:.3f}"
            )

    print(f"Inference time: {elapsed:.3f} seconds")

print("\nTesting completed!")
