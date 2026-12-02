from pathlib import Path
import re

# ==================================================
# CONFIGURATION
# ==================================================

BASE_DIR = Path.home() / "Desktop" / "3dshapes_detection" / "Dataset"

IMAGE_DIR = BASE_DIR / "images" / "train"
LABEL_DIR = BASE_DIR / "labels" / "train"

IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".bmp", ".webp"}

# Expected filename format: img0001, img0002, ...
FILENAME_PATTERN = re.compile(r"^img(\d+)$", re.IGNORECASE)


# ==================================================
# CHECK DATASET
# ==================================================

def check_dataset():

    print("=" * 60)
    print("                 DATASET CHECKER")
    print("=" * 60)

    # Check directories
    if not IMAGE_DIR.exists():
        print(f"[ERROR] Image directory not found: {IMAGE_DIR}")
        return

    if not LABEL_DIR.exists():
        print(f"[ERROR] Label directory not found: {LABEL_DIR}")
        return

    # Get image and label files
    images = [
        f for f in IMAGE_DIR.iterdir()
        if f.is_file() and f.suffix.lower() in IMAGE_EXTENSIONS
    ]

    labels = [
        f for f in LABEL_DIR.iterdir()
        if f.is_file() and f.suffix.lower() == ".txt"
    ]

    print(f"\nImage directory : {IMAGE_DIR}")
    print(f"Label directory : {LABEL_DIR}")
    print(f"Total images    : {len(images)}")
    print(f"Total labels    : {len(labels)}")

    # ==================================================
    # 1. CHECK IMAGE FILENAMES
    # ==================================================

    image_ids = {}
    invalid_images = []

    for image in images:
        match = FILENAME_PATTERN.fullmatch(image.stem)

        if not match:
            invalid_images.append(image.name)
            continue

        image_id = int(match.group(1))
        image_ids.setdefault(image_id, []).append(image.name)

    # ==================================================
    # 2. CHECK IMAGE SEQUENCE
    # ==================================================

    missing_numbers = []

    if image_ids:
        min_id = min(image_ids)
        max_id = max(image_ids)

        missing_numbers = [
            i for i in range(min_id, max_id + 1)
            if i not in image_ids
        ]

    duplicate_ids = {
        image_id: filenames
        for image_id, filenames in image_ids.items()
        if len(filenames) > 1
    }

    # ==================================================
    # 3. CHECK LABEL FILES
    # ==================================================

    image_stems = {
        image.stem.lower() for image in images
        if FILENAME_PATTERN.fullmatch(image.stem)
    }

    label_stems = {
        label.stem.lower() for label in labels
    }

    # Images without labels: allowed (background images)
    images_without_labels = sorted(
        image_stems - label_stems
    )

    # Labels without corresponding images
    orphan_labels = sorted(
        label_stems - image_stems
    )

    # Empty label files
    empty_labels = [
        label.name for label in labels
        if label.stat().st_size == 0
    ]

    # ==================================================
    # 4. PRINT RESULTS
    # ==================================================

    print("\n" + "=" * 60)
    print("                    RESULTS")
    print("=" * 60)

    print("\n[1] IMAGE FILENAMES")

    if invalid_images:
        print(f"[ERROR] Invalid filenames: {len(invalid_images)}")
        for name in invalid_images:
            print(f"  - {name}")
    else:
        print("[OK] All image filenames follow imgXXXX format.")

    if duplicate_ids:
        print(f"[ERROR] Duplicate numeric IDs: {len(duplicate_ids)}")
        for image_id, filenames in duplicate_ids.items():
            print(f"  - ID {image_id}: {filenames}")
    else:
        print("[OK] No duplicate numeric IDs.")

    print("\n[2] IMAGE SEQUENCE")

    if missing_numbers:
        print(f"[ERROR] Missing image numbers: {len(missing_numbers)}")
        print("  Missing IDs:")
        print("  " + ", ".join(
            f"img{i:04d}" for i in missing_numbers
        ))
    else:
        print("[OK] Image sequence has no missing numbers.")

    print("\n[3] IMAGE-LABEL MATCHING")

    if images_without_labels:
        print(
            f"[INFO] Images without label files: "
            f"{len(images_without_labels)}"
        )
        print("  These may be background images:")
        for name in images_without_labels:
            print(f"  - {name}")
    else:
        print("[OK] Every image has a corresponding label file.")

    if orphan_labels:
        print(f"[WARNING] Labels without images: {len(orphan_labels)}")
        for name in orphan_labels:
            print(f"  - {name}.txt")
    else:
        print("[OK] No orphan label files.")

    print("\n[4] EMPTY LABELS")

    if empty_labels:
        print(f"[INFO] Empty label files: {len(empty_labels)}")
        for name in empty_labels:
            print(f"  - {name}")
    else:
        print("[OK] No empty label files.")

    # ==================================================
    # 5. SUMMARY
    # ==================================================

    print("\n" + "=" * 60)
    print("                    SUMMARY")
    print("=" * 60)

    has_errors = bool(
        invalid_images
        or duplicate_ids
        or missing_numbers
        or orphan_labels
    )

    if has_errors:
        print("[FAILED] Dataset has structural problems.")
    else:
        print("[PASSED] Dataset structure is OK.")

    print(f"\nTotal images             : {len(images)}")
    print(f"Total label files        : {len(labels)}")
    print(f"Images without labels    : {len(images_without_labels)}")
    print(f"Empty label files        : {len(empty_labels)}")

    print("=" * 60)


if __name__ == "__main__":
    check_dataset()
