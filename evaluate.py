from pathlib import Path
from ultralytics import YOLO

# ==========================================
# CONFIGURATION
# ==========================================

PROJECT_DIR = Path(__file__).resolve().parent

MODEL_PATH = PROJECT_DIR / "runs" / "segment" / "train" / "weights" / "best.pt"
DATA_YAML = PROJECT_DIR / "YOLO_Dataset" / "data.yaml"
SOURCE_DIR = PROJECT_DIR / "Real_Dataset" / "images"

IMG_SIZE = 320
CONF_THRESHOLD = 0.25
DEVICE = 0

# ==========================================
# CHECK PATHS
# ==========================================

if not MODEL_PATH.exists():
    raise FileNotFoundError(f"Model not found: {MODEL_PATH}")

if not DATA_YAML.exists():
    raise FileNotFoundError(f"Dataset YAML not found: {DATA_YAML}")

if not SOURCE_DIR.exists():
    raise FileNotFoundError(f"Image directory not found: {SOURCE_DIR}")

# ==========================================
# LOAD MODEL
# ==========================================

model = YOLO(str(MODEL_PATH))

# ==========================================
# 1. VALIDATION ON TEST DATASET
# ==========================================

print("\n========== TEST VALIDATION ==========\n")

metrics = model.val(
    data=str(DATA_YAML),
    split="test",
    device=DEVICE,
    imgsz=IMG_SIZE,
    batch=1,
    workers=0,
    plots=True
)

print("\n========== VALIDATION COMPLETED ==========\n")

# ==========================================
# 2. PREDICTION ON REAL DATASET
# ==========================================

print("\n========== REAL DATASET PREDICTION ==========\n")

results = model.predict(
    source=str(SOURCE_DIR),
    imgsz=IMG_SIZE,
    conf=CONF_THRESHOLD,
    save=True
)

print("\n========== PREDICTION COMPLETED ==========\n")
