
"""
Cube Simulator - Spatial Sweep Processing
Direct AVI/MJPEG export for OPUS probe-controlled sweeps.
"""

import json
import subprocess
from pathlib import Path
from fractions import Fraction


MAX_OUTPUT_SIZE = 511


def probe_video(source):
    """Read video properties and count decoded frames."""

    command = [
        "ffprobe",
        "-v", "error",
        "-select_streams", "v:0",
        "-count_frames",
        "-show_streams",
        "-of", "json",
        str(source),
    ]

    result = subprocess.run(
        command,
        capture_output=True,
        text=True,
        check=True,
    )

    data = json.loads(result.stdout)

    if not data.get("streams"):
        raise ValueError("No se encontro una pista de video.")

    stream = data["streams"][0]

    frames = int(stream["nb_read_frames"])
    fps = Fraction(stream["r_frame_rate"])

    if frames < 1 or fps <= 0:
        raise ValueError("Video sin frames o FPS validos.")

    return {
        "width": int(stream["width"]),
        "height": int(stream["height"]),
        "frames": frames,
        "fps": str(fps),
        "codec": stream.get("codec_name"),
        "fourcc": stream.get("codec_tag_string"),
        "pixel_format": stream.get("pix_fmt"),
        "sar": stream.get("sample_aspect_ratio", "N/A"),
        "dar": stream.get("display_aspect_ratio", "N/A"),
    }


def validate_rectangle(rect, width, height):
    """Validate rectangle expressed as x, y, width, height."""

    x, y, w, h = map(int, rect)

    if x < 0 or y < 0 or w <= 0 or h <= 0:
        raise ValueError("Rectangulo no valido.")

    if x + w > width or y + h > height:
        raise ValueError("Rectangulo fuera de la imagen.")

    return x, y, w, h


def calculate_output_size(width, height, mode="auto"):
    """Reduce proportionally without enlarging small videos."""

    if mode == "original":
        return width, height

    if mode != "auto":
        raise ValueError("Modo de escalamiento no valido.")

    factor = min(
        1.0,
        MAX_OUTPUT_SIZE / max(width, height),
    )

    return (
        max(1, round(width * factor)),
        max(1, round(height * factor)),
    )


def export_spatial_sweep(
    source,
    destination,
    start_frame=0,
    end_frame=None,
    crop_roi=None,
    masks=None,
    scale_mode="auto",
    reverse=False,
    mask_coordinates="original",
):
    """
    Export a single AVI/MJPEG spatial sweep.

    Frame indexes are zero-based and inclusive.
    Mask coordinates can refer to the original image
    or to the cropped ROI.
    Crop is applied before black masks.
    No grayscale conversion.
    No OPUS 4D intervals.
    No ping-pong.
    """

    source = Path(source).resolve()
    destination = Path(destination).resolve()

    if not source.is_file():
        raise FileNotFoundError(source)

    if source == destination:
        raise ValueError("No se puede sobrescribir el original.")

    if destination.exists():
        raise FileExistsError(destination)

    if destination.suffix.lower() != ".avi":
        raise ValueError("La salida debe tener extension AVI.")

    info = probe_video(source)

    width = info["width"]
    height = info["height"]
    total = info["frames"]

    if end_frame is None:
        end_frame = total - 1

    if not 0 <= start_frame <= end_frame < total:
        raise ValueError("Rango de frames no valido.")

    expected_frames = end_frame - start_frame + 1

    filters = [
        f"trim=start_frame={start_frame}:"
        f"end_frame={end_frame + 1}"
    ]


    # Validate coordinate system.

    if mask_coordinates not in ("original", "roi"):
        raise ValueError(
            "Sistema de coordenadas no valido."
        )

    original_w = width
    original_h = height

    roi_x = 0
    roi_y = 0

    # Apply real spatial crop first.

    if crop_roi is not None:

        roi_x, roi_y, w, h = validate_rectangle(
            crop_roi,
            original_w,
            original_h
        )

        filters.append(
            f"crop={w}:{h}:{roi_x}:{roi_y}:exact=1"
        )

        width, height = w, h

    # Use full-resolution chroma during masking.
    # Final MJPEG format remains unchanged.

    if masks:
        filters.append("format=yuv444p")

    applied_masks = []

    # Apply masks after spatial crop.

    for rect in masks or []:

        if mask_coordinates == "original":

            x, y, w, h = validate_rectangle(
                rect,
                original_w,
                original_h
            )

            # Intersection with cropped image.

            left = max(x, roi_x)
            top = max(y, roi_y)

            right = min(
                x + w,
                roi_x + width
            )

            bottom = min(
                y + h,
                roi_y + height
            )

            # Ignore masks outside the ROI.

            if right <= left or bottom <= top:
                continue

            x = left - roi_x
            y = top - roi_y
            w = right - left
            h = bottom - top

        else:

            x, y, w, h = validate_rectangle(
                rect,
                width,
                height
            )

        filters.append(
            f"drawbox=x={x}:y={y}:w={w}:h={h}:"
            "color=black:t=fill"
        )

        applied_masks.append(
            (x, y, w, h)
        )

    # Optional proportional downscaling.
    out_w, out_h = calculate_output_size(
        width, height, scale_mode
    )

    if (out_w, out_h) != (width, height):
        filters.append(
            f"scale={out_w}:{out_h}:flags=area"
        )

    # Optional spatial direction reversal.
    if reverse:
        filters.append("reverse")

    filters.append("setpts=PTS-STARTPTS")

    destination.parent.mkdir(
        parents=True, exist_ok=True
    )

    command = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel", "error",
        "-n",
        "-i", str(source),
        "-map", "0:v:0",
        "-an",
        "-sn",
        "-dn",
        "-map_metadata", "-1",
        "-map_chapters", "-1",
        "-vf", ",".join(filters),
        "-c:v", "mjpeg",
        "-q:v", "1",
        "-pix_fmt", "yuvj420p",
        "-vtag", "MJPG",
        "-fps_mode", "passthrough",
        str(destination),
    ]

    subprocess.run(command, check=True)

    output = probe_video(destination)

    checks = {
        "codec": output["codec"] == "mjpeg",
        "fourcc": output["fourcc"] == "MJPG",
        "width": output["width"] == out_w,
        "height": output["height"] == out_h,
        "frames": output["frames"] == expected_frames,
        "fps": output["fps"] == info["fps"],
    }

    return {
        "source": str(source),
        "destination": str(destination),
        "original": info,
        "exported": output,
        "selected_frames": expected_frames,
        "masks_applied": len(applied_masks),
        "mask_coordinates": mask_coordinates,
        "applied_mask_rectangles": applied_masks,
        "crop_roi": crop_roi,
        "reverse": reverse,
        "filters": filters,
        "checks": checks,
        "validated": all(checks.values()),
    }
