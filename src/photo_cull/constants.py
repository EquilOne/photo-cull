import rawpy

IMAGE_EXTENSIONS = {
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
# (IMAGE_EXTENSIONS drives the scan).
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

RAW_OUTPUT_BITS_PER_SAMPLE: int = 8

RAW_POSTPROCESS_PARAMS: rawpy.Params = rawpy.Params(
    half_size=True,
    output_bps=RAW_OUTPUT_BITS_PER_SAMPLE,
    use_camera_wb=True,
    no_auto_bright=True,
)

PREVIEW_MAX_SIZE_PX = (1024, 1024)

EXPOSURE_ROUNDING_TOLERANCE_RATIO = 0.12
CLOCK_JITTER_TOLERANCE_SECONDS = 0.05
