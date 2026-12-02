from pathlib import Path
import shutil
from ultralytics import YOLO

def main():
    # Configuration
    PROJECT_DIR = Path(__file__).resolve().parent
    RUN_DIR = PROJECT_DIR / "runs" / "segment" / "train"

    DATA_YAML = PROJECT_DIR / "YOLO_Dataset" / "data.yaml"
    MODEL = "yolo11n-seg.pt"

    # 1. Remove previous training results
    if RUN_DIR.exists():
        shutil.rmtree(PROJECT_DIR / "runs")
        print(f"Deleted: {PROJECT_DIR / 'runs'}")

    # 2. Load model
    model = YOLO(MODEL)

    # 3. Train
    model.train(
        data=str(DATA_YAML),
        epochs=100,
        imgsz=512,
        batch=16,
        device=0,
        workers=4,
        amp=True,
        nbs=64,
        close_mosaic=10,
        project=str(PROJECT_DIR / "runs" / "segment"),
        name="train",
        exist_ok=True
    )

    print("Training completed.")

if __name__ == "__main__":
    main()