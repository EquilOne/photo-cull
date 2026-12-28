import rawpy as rp

IMG_FILE_TYPES = {
    ".jpg",
    ".jpeg",
    ".jpe",
    ".jfif",
    ".png",
    ".apng",
    ".gif",
    ".webp",
    ".tif",
    ".tiff",
    ".bmp",
    ".dib",
    ".heic",
    ".heif",
    ".avif",
    ".araw",
    ".arw",
    ".cr2",
    ".cr3",
    ".nef",
    ".orf",
    ".rw2",
    ".dng",
    ".raf",
    ".srw",
    ".pef",
    ".psd",
    ".svg",
    ".svgz",
    ".ico",
    ".xcf",
    ".exr",
    ".hdr",
    ".tga",
    ".jxl",
}

# Classification sets used to derive file_type for the manifest
# (IMG_FILE_TYPES drives the scan).
RAW_EXTENSIONS = {
    ".arw",
    ".cr2",
    ".cr3",
    ".nef",
    ".orf",
    ".rw2",
    ".dng",
    ".raf",
    ".srw",
    ".pef",
    ".araw",
}
JPEG_EXTENSIONS = {".jpg", ".jpeg", ".jpe", ".jfif"}

OUTPUT_BPS: int = 8

RAW_PARAMS: rp.Params = rp.Params(
    half_size=True,
    output_bps=OUTPUT_BPS,
    use_camera_wb=True,
    no_auto_bright=True,
)

THUMBNAIL_SIZE = (1024, 1024)

EXPOSURE_ROUNDING_TOL = 0.12
CLOCK_JITTER_TOL = 0.05
