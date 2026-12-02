from pathlib import Path
import shutil
from ultralytics import YOLO

MODEL_PATH = Path("runs/segment/train/weights/best.pt")
OUTPUT_DIR = Path("runs/segment/train/weights/best_ncnn_model")

# Remove previous exported model
if OUTPUT_DIR.exists():
    shutil.rmtree(OUTPUT_DIR)
    print("Deleted old NCNN model.")

# Load trained model
model = YOLO(str(MODEL_PATH))

# Export to NCNN
model.export(
    format="ncnn",
    imgsz=320
)

print("NCNN export completed.")
