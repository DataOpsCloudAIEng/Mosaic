"""Choose the best photos of an update and prepare them for the web.

Everything here runs locally: photos are never sent to an AI service.
"""

import io
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import median

from PIL import Image, ImageCms, ImageFilter, ImageOps, ImageStat
from pillow_heif import register_heif_opener

register_heif_opener()

EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif"}
MAX_CHOSEN = 10
MIN_LONG_SIDE = 800
WEB_LONG_SIDE = 1600
DUPLICATE_DISTANCE = 10  # differing bits out of 64
BLUR_RATIO = 0.2  # of the folder's median sharpness

EXIF_IFD, DATE_TAKEN, DATE_CHANGED = 0x8769, 0x9003, 0x0132


@dataclass(frozen=True)
class Photo:
    path: Path
    taken: datetime
    has_exif_date: bool
    sharpness: float
    exposure: float
    fingerprint: int

    @property
    def score(self) -> float:
        return self.sharpness**0.5 * self.exposure


def date_taken(image: Image.Image) -> datetime | None:
    exif = image.getexif()
    raw = exif.get_ifd(EXIF_IFD).get(DATE_TAKEN) or exif.get(DATE_CHANGED)
    try:
        # Cameras rarely record a timezone. UTC is close enough for a 7-day wait.
        return datetime.strptime(str(raw).strip("\0 "), "%Y:%m:%d %H:%M:%S").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def measure_sharpness(grey: Image.Image) -> float:
    """Sharpness of the crispest area, so a blurred background doesn't count against a photo."""
    # The filter leaves the outermost pixels untouched, which would make every photo look sharp.
    edges = ImageOps.crop(grey.filter(ImageFilter.FIND_EDGES), 1)
    width, height = edges.size
    best = 0.0
    for row in range(4):
        for column in range(4):
            box = (column * width // 4, row * height // 4, (column + 1) * width // 4, (row + 1) * height // 4)
            best = max(best, ImageStat.Stat(edges.crop(box)).var[0])
    return best


def measure_exposure(grey: Image.Image) -> float:
    """1.0 for a well-exposed photo, falling towards 0.1 when shadows or highlights are lost."""
    histogram = grey.histogram()
    lost = (sum(histogram[:6]) + sum(histogram[250:])) / sum(histogram)
    return max(0.1, 1 - lost)


def fingerprint(grey: Image.Image) -> int:
    pixels = grey.resize((9, 8), Image.Resampling.LANCZOS).tobytes()
    bits = 0
    for row in range(8):
        for column in range(8):
            bits = bits << 1 | (pixels[row * 9 + column] > pixels[row * 9 + column + 1])
    return bits


def read_photo(path: Path, added: datetime) -> Photo | None:
    """Measure a photo, or return None if it is too small for the website."""
    with Image.open(path) as image:
        if max(image.size) < MIN_LONG_SIDE:
            return None
        taken = date_taken(image)
        image.draft("L", (1024, 1024))  # faster decoding of large JPEGs
        grey = ImageOps.exif_transpose(image).convert("L")
    grey.thumbnail((512, 512))
    if taken and taken > added + timedelta(days=1):
        taken = None  # the camera clock was wrong
    return Photo(
        path=path,
        taken=taken or added,
        has_exif_date=taken is not None,
        sharpness=measure_sharpness(grey),
        exposure=measure_exposure(grey),
        fingerprint=fingerprint(grey),
    )


def choose(photos: list[Photo], limit: int = MAX_CHOSEN) -> list[Photo]:
    """Drop blurry photos and near-duplicates, then pick the best across the whole period."""
    if not photos:
        return []
    cutoff = median(photo.sharpness for photo in photos) * BLUR_RATIO
    kept: list[Photo] = []
    for photo in sorted(photos, key=lambda p: p.score, reverse=True):
        is_copy = any((photo.fingerprint ^ other.fingerprint).bit_count() <= DUPLICATE_DISTANCE for other in kept)
        if photo.sharpness >= cutoff and not is_copy:
            kept.append(photo)
    kept.sort(key=lambda p: (p.taken, p.path.name))
    if len(kept) <= limit:
        return kept
    # One winner per equal slice of time, so a single day cannot fill the page.
    slices = [kept[i * len(kept) // limit : (i + 1) * len(kept) // limit] for i in range(limit)]
    return [max(part, key=lambda p: p.score) for part in slices]


def save_for_web(source: Path, target: Path) -> None:
    """Save a resized JPEG holding only pixels: no GPS, camera or other metadata."""
    with Image.open(source) as original:
        profile = original.info.get("icc_profile")
        image = ImageOps.exif_transpose(original)
        if profile and image.mode == "RGB":
            try:
                image = ImageCms.profileToProfile(
                    image, ImageCms.ImageCmsProfile(io.BytesIO(profile)), ImageCms.createProfile("sRGB")
                )
            except ImageCms.PyCMSError:
                pass  # unusable colour profile: keep the colours as they are
        image = image.convert("RGB")
        image.thumbnail((WEB_LONG_SIDE, WEB_LONG_SIDE), Image.Resampling.LANCZOS)
        clean = Image.new("RGB", image.size)
        clean.paste(image)
    clean.save(target, "JPEG", quality=82, optimize=True, progressive=True)
