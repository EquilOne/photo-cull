from __future__ import annotations

import io
import math
from enum import StrEnum
from pathlib import Path
from statistics import median

import imagehash
import numpy as np
import rawpy
from numpy.typing import NDArray
from PIL import Image, ImageOps
from PIL.Image import Resampling

from .constants import PREVIEW_MAX_SIZE_PX, RAW_POSTPROCESS_PARAMS
from .ingest import FileType, ManifestEntry, ReviewFlag, ScoreStatus


class PreviewDecodeError(Exception):
    """A file could not be turned into a preview."""


class TileMetric(StrEnum):
    LAPLACIAN_VARIANCE = "laplacian_variance"
    TENENGRAD_TOTAL = "tenengrad_total"
    TENENGRAD_HORIZONTAL = "tenengrad_horizontal"
    TENENGRAD_VERTICAL = "tenengrad_vertical"


def decode_raw_preview(entry: ManifestEntry) -> Image.Image:
    try:
        with rawpy.imread(entry.path) as raw:
            thumb: rawpy.Thumbnail = raw.extract_thumb()
    except (rawpy.LibRawNoThumbnailError, rawpy.LibRawUnsupportedThumbnailError):
        try:
            with rawpy.imread(entry.path) as raw:
                rgb: NDArray = raw.postprocess(params=RAW_POSTPROCESS_PARAMS)
        except (rawpy.LibRawError, OSError) as e:
            raise PreviewDecodeError(f"Image decode failed: {e}") from e
        return Image.fromarray(rgb).convert("L")
    thumb_data = thumb.data
    if isinstance(thumb_data, bytes):
        try:
            with Image.open(io.BytesIO(thumb_data)) as img:
                return ImageOps.exif_transpose(img).convert("L")
        except OSError as e:
            raise PreviewDecodeError(f"Failed to create image preview: {e}") from e
    return Image.fromarray(thumb_data).convert("L")


def load_preview(entry: ManifestEntry) -> Image.Image:
    if entry.file_type is FileType.RAW:
        img = decode_raw_preview(entry)
        img.thumbnail(PREVIEW_MAX_SIZE_PX, Resampling.LANCZOS)
        return img
    elif entry.file_type is FileType.JPEG:
        try:
            with Image.open(entry.path) as img:
                img_gray = ImageOps.exif_transpose(img).convert("L")
                img_gray.thumbnail(PREVIEW_MAX_SIZE_PX, Resampling.LANCZOS)
                return img_gray
        except OSError as e:
            raise PreviewDecodeError(f"Failed to create image preview: {e}") from e

    else:
        raise PreviewDecodeError(
            f"{entry.file_type} cannot be turned into a image preview"
        )


def compute_global_sharpness(
    tile_laplacian_variances: tuple[float, ...],
) -> float:
    return float(median(tile_laplacian_variances))


def compute_tile_laplacian_variance(tile_luma: np.ndarray) -> float:
    center_luma = tile_luma[1:-1, 1:-1]
    laplacian_responses = (
        4 * center_luma
        - tile_luma[:-2, 1:-1]
        - tile_luma[2:, 1:-1]
        - tile_luma[1:-1, :-2]
        - tile_luma[1:-1, 2:]
    )
    return float(laplacian_responses.var())


def compute_tile_tenengrad(tile_luma: np.ndarray) -> tuple[float, float, float]:
    vert_grad, horiz_grad = np.gradient(tile_luma)
    grad_mag_sq = horiz_grad**2 + vert_grad**2
    total = float(grad_mag_sq.mean())
    horiz_strength = float((horiz_grad**2).mean())
    vert_strength = float((vert_grad**2).mean())
    return total, horiz_strength, vert_strength


def compute_tile_metrics(
    preview_luma: np.ndarray,
) -> (
    tuple[tuple[float, ...], tuple[float, ...], tuple[float, ...], tuple[float, ...]]
    | None
):
    image_height, image_width = preview_luma.shape
    tile_height, tile_width = image_height // 3, image_width // 3
    if tile_height < 3 or tile_width < 3:
        return None
    laplacian_variances: list[float] = []
    tenengrad_totals: list[float] = []
    horiz_strengths: list[float] = []
    vert_strengths: list[float] = []
    for tile_row in range(3):
        for tile_col in range(3):
            r0 = tile_row * tile_height
            r1 = (tile_row + 1) * tile_height if tile_row < 2 else image_height
            c0 = tile_col * tile_width
            c1 = (tile_col + 1) * tile_width if tile_col < 2 else image_width
            tile_luma = preview_luma[r0:r1, c0:c1].astype(np.float32)
            tenengrad_total, horiz_strength, vert_strength = compute_tile_tenengrad(
                tile_luma
            )
            laplacian_variances.append(compute_tile_laplacian_variance(tile_luma))
            tenengrad_totals.append(tenengrad_total)
            horiz_strengths.append(horiz_strength)
            vert_strengths.append(vert_strength)

    return (
        tuple(laplacian_variances),
        tuple(tenengrad_totals),
        tuple(horiz_strengths),
        tuple(vert_strengths),
    )


def apply_exposure_metrics(entry: ManifestEntry, pixels: NDArray) -> float:
    median_luma = float(np.median(pixels))
    entry.preview_median_luma = median_luma
    entry.estimated_ev = estimate_ev(median_luma)
    near_black = float(np.mean(pixels <= 2))
    near_white = float(np.mean(pixels >= 253))
    entry.preview_near_black_fraction = near_black
    entry.preview_near_white_fraction = near_white

    flags: frozenset[ReviewFlag] = entry.review_flags or frozenset()
    if near_black >= 0.30:
        flags = flags.union({ReviewFlag.NEAR_BLACK})
    if near_white >= 0.30:
        flags = flags.union({ReviewFlag.NEAR_WHITE})
    entry.review_flags = flags

    exposure_fit = 0.8 if near_black >= 0.50 or near_white >= 0.50 else 1.0
    entry.exposure_fit = exposure_fit
    return exposure_fit


def estimate_ev(median_luma: float) -> float:
    return math.log2((median_luma + 1.0) / 128.0)


def percentile_ranks(values: np.ndarray) -> np.ndarray:
    order = np.argsort(values)
    ranks = np.empty_like(order, dtype=np.float64)
    ranks[order] = np.arange(len(values))
    return ranks / max(len(values) - 1, 1)


def score_manifest(manifest: list[ManifestEntry]) -> None:
    """Score each manifest entry in place."""
    for entry in manifest:
        if entry.file_type is FileType.OTHER:
            entry.score_status = ScoreStatus.UNSCORED
            entry.unscored_reason = f"Unsupported file type: {Path(entry.path).suffix}"
            continue
        try:
            preview_image = load_preview(entry)
        except PreviewDecodeError as e:
            entry.score_status = ScoreStatus.UNSCORED
            entry.unscored_reason = f"Image could not be scored: {e}"
            continue
        pixels = np.asarray(preview_image, dtype=np.float32)
        exposure_fit: float = apply_exposure_metrics(entry, pixels)
        metrics = compute_tile_metrics(pixels)
        if metrics is None:
            entry.score_status = ScoreStatus.UNSCORED
            entry.unscored_reason = "Image could not be scored: image size is too small"
            continue

        (
            entry.tile_laplacian_variances,
            entry.tile_tenengrad_totals,
            entry.tile_tenengrad_horiz_strengths,
            entry.tile_tenengrad_vert_strengths,
        ) = metrics
        sharpness = compute_global_sharpness(entry.tile_laplacian_variances)
        composite_score: float = sharpness * exposure_fit
        entry.composite_score = composite_score
        entry.score_status = ScoreStatus.SCORED
        entry.sharpness = sharpness
        entry.phash = str(imagehash.phash(preview_image, hash_size=8))
