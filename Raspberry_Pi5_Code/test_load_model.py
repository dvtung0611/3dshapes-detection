
from ultralytics import YOLO

MODEL_PATH = "best_ncnn_model"

print("Loading NCNN model...")

model = YOLO(MODEL_PATH)

print("\nModel loaded successfully!")
print("Task:", model.task)
print("Classes:", model.names)

print("\nNCNN model is ready for inference!")

