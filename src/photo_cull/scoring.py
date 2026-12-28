from __future__ import annotations

import io
import math
from enum import StrEnum
from pathlib import Path
from statistics import median

import imagehash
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


class TileMetrics(StrEnum):
    T_LAP_VAR = "t_lap_var"
    TEN_TOTAL = "ten_total"
    HORIZ_STRENGTH = "horiz_strength"
    VERT_STRENGTH = "vert_strength"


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


def global_sharpness(
    tile_lap_scores: tuple[float, ...],
) -> float:
    return float(median(tile_lap_scores))


def tile_laplacian_variance(t_lum_float: np.ndarray) -> float:
    ctr_luma = t_lum_float[1:-1, 1:-1]
    lap_resps = (
        4 * ctr_luma
        - t_lum_float[:-2, 1:-1]
        - t_lum_float[2:, 1:-1]
        - t_lum_float[1:-1, :-2]
        - t_lum_float[1:-1, 2:]
    )
    return float(lap_resps.var())


def tile_tenengrad(t_lum_float: np.ndarray) -> tuple[float, float, float]:
    vert_grad, horiz_grad = np.gradient(t_lum_float)
    grad_mag_sq = horiz_grad**2 + vert_grad**2
    total = float(grad_mag_sq.mean())
    horiz_strength = float((horiz_grad**2).mean())
    vert_strength = float((vert_grad**2).mean())
    return total, horiz_strength, vert_strength


def tile_metrics(
    pv_luma: np.ndarray,
) -> (
    tuple[tuple[float, ...], tuple[float, ...], tuple[float, ...], tuple[float, ...]]
    | None
):
    img_h, img_w = pv_luma.shape
    tile_h, tile_w = img_h // 3, img_w // 3
    if tile_h < 3 or tile_w < 3:
        return None
    t_lap_vars: list[float] = []
    ten_totals: list[float] = []
    ten_hstrengths: list[float] = []
    ten_vstrengths: list[float] = []
    for t_row in range(3):
        for t_col in range(3):
            r0 = t_row * tile_h
            r1 = (t_row + 1) * tile_h if t_row < 2 else img_h
            c0 = t_col * tile_w
            c1 = (t_col + 1) * tile_w if t_col < 2 else img_w
            t_luma = pv_luma[r0:r1, c0:c1]
            t_lum_float = t_luma.astype(np.float32)
            ten_total, horiz_strength, vert_strength = tile_tenengrad(t_lum_float)
            t_lap_vars.append(tile_laplacian_variance(t_lum_float))
            ten_totals.append(ten_total)
            ten_hstrengths.append(horiz_strength)
            ten_vstrengths.append(vert_strength)

    return (
        tuple(t_lap_vars),
        tuple(ten_totals),
        tuple(ten_hstrengths),
        tuple(ten_vstrengths),
    )


def calc_exposure_fit(entry: ManifestEntry, pixels: NDArray) -> float:
    median_luma = float(np.median(pixels))
    entry.preview_median_luma = median_luma
    entry.ev_est = estimate_ev(median_luma)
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


def estimate_ev(median_luma: float) -> float:
    return math.log2((median_luma + 1.0) / 128.0)


def percentile_ranks(values: np.ndarray) -> np.ndarray:
    order = np.argsort(values)
    ranks = np.empty_like(order, dtype=np.float64)
    ranks[order] = np.arange(len(values))
    return ranks / max(len(values) - 1, 1)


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
        exposure_fit: float = calc_exposure_fit(entry, pixels)
        t_metrics = tile_metrics(pixels)
        if t_metrics is None:
            entry.score_status = ScoreStatus.UNSCORED
            entry.unscorable_reason = (
                "Image could not be scored: image size is too small"
            )
            scored_manifest.append(entry)
            continue

        (
            entry.tile_laplacian_var,
            entry.tile_tenengrad_total,
            entry.tenengrad_horiz_strength,
            entry.tenengrad_vert_strength,
        ) = t_metrics
        sharpness = global_sharpness(entry.tile_laplacian_var)
        composite_score: float = sharpness * exposure_fit
        entry.composite_score = composite_score
        entry.score_status = ScoreStatus.SCORED
        entry.sharpness = sharpness
        entry.phash = str(imagehash.phash(img_prev, hash_size=8))

        scored_manifest.append(entry)
    return scored_manifest
