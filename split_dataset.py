from pathlib import Path
import shutil
from collections import Counter
from sklearn.model_selection import train_test_split

# ==========================================
# 1. CONFIGURATION
# ==========================================

SOURCE_DIR = Path(
    r"C:\Users\VanTungDinh\Desktop\3dshapes_detection\Dataset"
)

OUTPUT_DIR = SOURCE_DIR.parent / "YOLO_Dataset"

IMAGE_DIR = SOURCE_DIR / "images" / "train"
LABEL_DIR = SOURCE_DIR / "labels" / "train"

IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".bmp", ".webp"}

RANDOM_SEED = 42

CLASS_NAMES = {
    0: "Cuboid",
    1: "Cube",
    2: "Cylinder"
}

# ==========================================
# 2. READ LABELS
# ==========================================

def get_image_classes(label_path):
    """Return the set of classes appearing in an image."""

    classes = set()

    with open(label_path, "r", encoding="utf-8") as f:
        for line_number, line in enumerate(f, start=1):
            line = line.strip()

            if not line:
                continue

            parts = line.split()

            try:
                class_id = int(parts[0])
            except (ValueError, IndexError):
                raise ValueError(
                    f"Invalid label: {label_path}, line {line_number}"
                )

            if class_id not in CLASS_NAMES:
                raise ValueError(
                    f"Unknown class ID {class_id} in {label_path}"
                )

            classes.add(class_id)

    return classes


# ==========================================
# 3. COLLECT IMAGE-LABEL PAIRS
# ==========================================

if not IMAGE_DIR.exists():
    raise FileNotFoundError(f"Image directory not found: {IMAGE_DIR}")

if not LABEL_DIR.exists():
    raise FileNotFoundError(f"Label directory not found: {LABEL_DIR}")

images = {
    p.stem: p
    for p in IMAGE_DIR.iterdir()
    if p.is_file() and p.suffix.lower() in IMAGE_EXTENSIONS
}

labels = {
    p.stem: p
    for p in LABEL_DIR.glob("*.txt")
}

# Check labels without corresponding images
orphan_labels = set(labels) - set(images)

if orphan_labels:
    raise ValueError(
        "Labels without corresponding images:\n"
        f"{sorted(orphan_labels)[:10]}"
    )

samples = []

for stem, image_path in images.items():

    label_path = labels.get(stem)

    # Image without a label file = background image
    if label_path is None:
        class_set = set()
    else:
        class_set = get_image_classes(label_path)

    # Use class combination as stratification category
    pattern = tuple(sorted(class_set))

    samples.append({
        "stem": stem,
        "image": image_path,
        "label": label_path,
        "pattern": pattern,
        "classes": class_set
    })

background_count = sum(
    1 for sample in samples
    if sample["label"] is None or not sample["classes"]
)

print(f"Total images: {len(samples)}")
print(f"Background images: {background_count}")
print(f"Images with objects: {len(samples) - background_count}")


# ==========================================
# 4. STRATIFIED SPLIT
# ==========================================

if len(samples) != 1250:
    print(f"WARNING: Expected 1250 samples, found {len(samples)}")

indices = list(range(len(samples)))

# Assign a representative category to each image
stratify_labels = []

for sample in samples:
    classes = sample["classes"]

    if len(classes) == 0:
        category = "BACKGROUND"

    elif len(classes) == 1:
        category = str(next(iter(classes)))

    else:
        category = "MULTI"

    stratify_labels.append(category)

print("\nStratification categories:")
for category, count in Counter(stratify_labels).items():
    print(f"{category}: {count}")

# 70% train, 30% temporary
train_idx, temp_idx = train_test_split(
    indices,
    test_size=0.30,
    random_state=RANDOM_SEED,
    stratify=stratify_labels
)

# 20% validation, 10% test
temp_labels = [stratify_labels[i] for i in temp_idx]

val_idx, test_idx = train_test_split(
    temp_idx,
    test_size=1/3,
    random_state=RANDOM_SEED,
    stratify=temp_labels
)

splits = {
    "train": train_idx,
    "val": val_idx,
    "test": test_idx
}


# ==========================================
# 5. COPY DATASET
# ==========================================

for split_name, split_indices in splits.items():

    image_output = OUTPUT_DIR / "images" / split_name
    label_output = OUTPUT_DIR / "labels" / split_name

    image_output.mkdir(parents=True, exist_ok=True)
    label_output.mkdir(parents=True, exist_ok=True)

    for idx in split_indices:
        sample = samples[idx]

        # Always copy image
        shutil.copy2(
            sample["image"],
            image_output / sample["image"].name
        )

        # Copy label only if it exists
        if sample["label"] is not None:
            shutil.copy2(
                sample["label"],
                label_output / sample["label"].name
            )


# ==========================================
# 6. STATISTICS
# ==========================================

print("\n========== DATASET SPLIT SUMMARY ==========")

for split_name, split_indices in splits.items():

    class_counts = Counter()
    background_images = 0

    for idx in split_indices:
        sample = samples[idx]

        if not sample["classes"]:
            background_images += 1

        class_counts.update(sample["classes"])

    print(f"\n{split_name.upper()}")
    print(f"Total images: {len(split_indices)}")
    print(f"Background images: {background_images}")

    for class_id, class_name in CLASS_NAMES.items():
        print(
            f"{class_name} (class {class_id}): "
            f"{class_counts[class_id]} images"
        )

print("\n===========================================")
print(f"Dataset saved to: {OUTPUT_DIR}")
print("Dataset splitting completed!")

