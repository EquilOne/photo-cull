from __future__ import annotations

import io
from pathlib import Path

import numpy as np
import rawpy as rp
from numpy.typing import NDArray
from PIL import Image, ImageOps
from PIL.Image import Resampling

from .constants import RAW_PARAMS, THUMBNAIL_SIZE
from .ingest import FileType, ManifestEntry, ReviewFlag, ScoreStatus

__all__ = ["ManifestEntry"]


class PreviewFailure(Exception):
    """A file could not be turned into a preview."""


def decode_raw(file: ManifestEntry) -> Image.Image:
    try:
        with rp.imread(file.path) as raw:
            thumb: rp.Thumbnail = raw.extract_thumb()
    except (rp.LibRawNoThumbnailError, rp.LibRawUnsupportedThumbnailError):
        try:
            with rp.imread(file.path) as raw:
                rgb: NDArray = raw.postprocess(params=RAW_PARAMS)
        except (rp.LibRawError, OSError) as e:
            raise PreviewFailure(f"Image decode failed: {e}") from e
        return Image.fromarray(rgb).convert("L")
    data = thumb.data
    if isinstance(data, bytes):
        try:
            with Image.open(io.BytesIO(data)) as img:
                return ImageOps.exif_transpose(img).convert("L")
        except OSError as e:
            raise PreviewFailure(f"Failed to create image preview: {e}") from e
    return Image.fromarray(data).convert("L")


def to_preview(entry: ManifestEntry) -> Image.Image:
    if entry.file_type is FileType.RAW:
        img = decode_raw(entry)
        img.thumbnail(THUMBNAIL_SIZE, Resampling.LANCZOS)
        return img
    elif entry.file_type is FileType.JPEG:
        try:
            with Image.open(entry.path) as img:
                img_gray = ImageOps.exif_transpose(img).convert("L")
                img_gray.thumbnail(THUMBNAIL_SIZE, Resampling.LANCZOS)
                return img_gray
        except OSError as e:
            raise PreviewFailure(f"Failed to create image preview: {e}") from e

    else:
        raise PreviewFailure(f"{entry.file_type} cannot be turned into a image preview")


def calc_sharpness(img: Image.Image, pixels: NDArray) -> float | None:
    img_size = img.size
    img_min = 3
    if any(val <= img_min for val in img_size):
        return None
    center = pixels[1:-1, 1:-1]
    top = pixels[:-2, 1:-1]
    bottom = pixels[2:, 1:-1]
    left = pixels[1:-1, :-2]
    right = pixels[1:-1, 2:]
    lap = (4 * center) - top - bottom - left - right
    return float(lap.var())


def calc_exposure_fit(entry: ManifestEntry, pixels: NDArray) -> float:
    entry.preview_median_luma = float(np.median(pixels))
    near_black = float(np.mean(pixels <= 2))
    near_white = float(np.mean(pixels >= 253))
    entry.preview_near_black_fraction = near_black
    entry.preview_near_white_fraction = near_white

    flags: frozenset[ReviewFlag] = entry.review_flags or frozenset()
    if near_black >= 0.30:
        flags = flags.union({ReviewFlag.RNBLACK})
    if near_white >= 0.30:
        flags = flags.union({ReviewFlag.RNWHITE})
    entry.review_flags = flags

    fit = 0.8 if near_black >= 0.50 or near_white >= 0.50 else 1.0
    entry.exposure_fit = fit
    return fit


def score_imgs(manifest: list[ManifestEntry]) -> list[ManifestEntry]:
    scored_manifest = []
    for entry in manifest:
        if entry.file_type is FileType.OTHER:
            entry.score_status = ScoreStatus.UNSCORED
            entry.unscorable_reason = (
                f"Unsupported file type: {Path(entry.path).suffix}"
            )
            scored_manifest.append(entry)
            continue
        try:
            img_prev = to_preview(entry)
        except PreviewFailure as e:
            entry.score_status = ScoreStatus.UNSCORED
            entry.unscorable_reason = f"Image could not be scored: {e}"
            scored_manifest.append(entry)
            continue
        pixels = np.asarray(img_prev, dtype=np.float32)
        sharpness = calc_sharpness(img_prev, pixels)
        exposure_fit: float = calc_exposure_fit(entry, pixels)
        if sharpness is not None:
            composite_score: float = sharpness * exposure_fit
            entry.composite_score = composite_score
            entry.score_status = ScoreStatus.SCORED
            entry.sharpness = sharpness
        else:
            entry.score_status = ScoreStatus.UNSCORED
            entry.unscorable_reason = (
                "Image could not be scored: image size is too small"
            )
        scored_manifest.append(entry)
    return scored_manifest
