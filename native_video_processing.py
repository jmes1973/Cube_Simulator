import json
import subprocess
from pathlib import Path
from fractions import Fraction


def run_command(command):

    result = subprocess.run(
        command,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace"
    )

    if result.returncode != 0:
        raise RuntimeError(result.stderr)

    return result.stdout


def probe_video(path):

    command = [
        "ffprobe",
        "-v", "error",
        "-select_streams", "v:0",
        "-count_frames",
        "-show_streams",
        "-show_format",
        "-of", "json",
        str(path)
    ]

    data = json.loads(run_command(command))

    if not data.get("streams"):
        raise RuntimeError("No video stream found")

    stream = data["streams"][0]

    rate = stream.get("avg_frame_rate", "0/0")

    if rate in ("0/0", "0"):
        rate = stream.get("r_frame_rate", "0/0")

    fps = float(Fraction(rate)) if rate not in (
        "0/0", "0"
    ) else 0.0

    frames = stream.get(
        "nb_read_frames",
        stream.get("nb_frames", "0")
    )

    return {
        "path": str(path),
        "width": int(stream["width"]),
        "height": int(stream["height"]),
        "codec": stream.get("codec_name"),
        "pixel_format": stream.get("pix_fmt"),
        "fps_exact": rate,
        "fps": fps,
        "frame_count": int(frames) if str(frames).isdigit() else 0,
        "duration": float(
            stream.get(
                "duration",
                data["format"].get("duration", 0)
            )
        ),
        "container": data["format"].get("format_name"),
        "size": int(data["format"].get("size", 0))
    }


def validate_roi(roi, width, height):

    x, y, w, h = map(int, roi)

    if x < 0 or y < 0 or w <= 0 or h <= 0:
        raise ValueError("Invalid ROI coordinates")

    if x + w > width or y + h > height:
        raise ValueError("ROI exceeds source dimensions")

    return x, y, w, h


def export_avi_ffv1(source, destination, filters):

    source = Path(source)
    destination = Path(destination)

    if not source.is_file():
        raise FileNotFoundError(source)

    if source.resolve() == destination.resolve():
        raise ValueError("Cannot overwrite source")

    if destination.exists():
        raise FileExistsError(destination)

    if source.suffix.lower() != ".avi":
        raise ValueError("This initial motor supports AVI only")

    if destination.suffix.lower() != ".avi":
        raise ValueError("Destination must be AVI")

    command = [
        "ffmpeg",
        "-hide_banner",
        "-v", "error",
        "-n",
        "-i", str(source),
        "-map", "0:v:0",
        "-vf", filters,
        "-c:v", "ffv1",
        "-level", "3",
        "-pix_fmt", "bgr0",
        "-fps_mode", "passthrough",
        "-map_metadata", "-1",
        "-map_chapters", "-1",
        "-an",
        str(destination)
    ]

    run_command(command)

    return probe_video(destination)


def validate_output(original, exported, width, height):

    checks = {
        "width": exported["width"] == width,
        "height": exported["height"] == height,
        "frame_count": (
            original["frame_count"] > 0 and
            original["frame_count"] == exported["frame_count"]
        ),
        "fps": (
            original["fps"] > 0 and
            abs(original["fps"] - exported["fps"]) < 0.000001
        ),
        "duration": abs(
            original["duration"] - exported["duration"]
        ) < 0.001,
        "container": original["container"] == exported["container"]
    }

    return {
        "checks": checks,
        "valid": all(checks.values())
    }


def frame_hashes(path, filters):

    command = [
        "ffmpeg",
        "-v", "error",
        "-i", str(path),
        "-map", "0:v:0",
        "-vf", filters,
        "-fps_mode", "passthrough",
        "-f", "framehash",
        "-hash", "sha256",
        "-"
    ]

    output = run_command(command)

    return [
        line.split(",")[-1].strip()
        for line in output.splitlines()
        if line.strip() and line.strip()[0].isdigit()
    ]


def crop_native(source, destination, roi):

    original = probe_video(source)

    x, y, w, h = validate_roi(
        roi,
        original["width"],
        original["height"]
    )

    crop = f"crop={w}:{h}:{x}:{y}:exact=1"

    exported = export_avi_ffv1(
        source,
        destination,
        f"{crop},format=bgr0"
    )

    validation = validate_output(
        original, exported, w, h
    )

    source_hashes = frame_hashes(
        source, f"{crop},format=bgr24"
    )

    output_hashes = frame_hashes(
        destination, "format=bgr24"
    )

    identical = sum(
        a == b for a, b in zip(
            source_hashes, output_hashes
        )
    )

    pixel_validation = (
        len(source_hashes) > 0 and
        len(source_hashes) == len(output_hashes) and
        identical == len(source_hashes)
    )

    return {
        "original": original,
        "exported": exported,
        "roi": [x, y, w, h],
        "validation": validation,
        "pixel_validation": {
            "source_frames": len(source_hashes),
            "output_frames": len(output_hashes),
            "identical_frames": identical,
            "valid": pixel_validation
        },
        "valid": validation["valid"] and pixel_validation
    }


def scale_to_square(source, destination, size=511):

    original = probe_video(source)

    w = original["width"]
    h = original["height"]

    size = int(size)

    if size <= 0:
        raise ValueError("Invalid output size")

    factor = size / max(w, h)

    new_w = max(1, min(size, round(w * factor)))
    new_h = max(1, min(size, round(h * factor)))

    pad_x = (size - new_w) // 2
    pad_y = (size - new_h) // 2

    if factor < 1:
        method = "area"
    elif factor > 1:
        method = "bicubic"
    else:
        method = "none"

    filters = []

    if method != "none":
        filters.append(
            f"scale={new_w}:{new_h}:flags={method}"
        )

    if new_w != size or new_h != size:
        filters.append(
            f"pad={size}:{size}:{pad_x}:{pad_y}:black"
        )

    filters.extend([
        "setsar=1",
        "format=bgr0"
    ])

    exported = export_avi_ffv1(
        source,
        destination,
        ",".join(filters)
    )

    validation = validate_output(
        original, exported, size, size
    )

    return {
        "original": original,
        "exported": exported,
        "scale_factor": factor,
        "interpolation": method,
        "useful_width": new_w,
        "useful_height": new_h,
        "padding": {
            "left": pad_x,
            "right": size-new_w-pad_x,
            "top": pad_y,
            "bottom": size-new_h-pad_y
        },
        "validation": validation,
        "valid": validation["valid"]
    }
