import hashlib
import os
import subprocess
import tempfile

from pathlib import Path
from fractions import Fraction

import numpy as np
import pydicom

from pydicom.misc import is_dicom
from pydicom.pixels import pixel_array, iter_pixels


def is_dicom_source(path):

    path = Path(path)

    if not path.is_file():
        return False

    if is_dicom(path):
        return True

    if path.suffix.lower() == ".dcm":
        try:
            ds = pydicom.dcmread(
                path,
                stop_before_pixels=True
            )

            return (
                "Rows" in ds
                and "Columns" in ds
            )

        except Exception:
            return False

    return False


def probe_dicom(path):

    path = Path(path)

    if not is_dicom_source(path):
        raise ValueError("Invalid DICOM source")

    ds = pydicom.dcmread(
        path,
        stop_before_pixels=True
    )

    uid = ds.file_meta.TransferSyntaxUID

    width = int(ds.Columns)
    height = int(ds.Rows)
    frames = int(ds.get("NumberOfFrames", 1))
    samples = int(ds.get("SamplesPerPixel", 1))
    bits = int(ds.BitsAllocated)

    if width <= 0 or height <= 0 or frames <= 0:
        raise ValueError("Invalid DICOM dimensions")

    if "FrameTimeVector" in ds:
        raise ValueError(
            "Variable frame timing is not supported yet"
        )

    frame_time = ds.get("FrameTime")
    cine_rate = ds.get("CineRate")

    if frame_time and float(frame_time) > 0:

        fps = (
            Fraction(1000) /
            Fraction(str(frame_time))
        ).limit_denominator(100000)

        fps_source = "FrameTime"

    elif cine_rate and float(cine_rate) > 0:

        fps = Fraction(str(cine_rate))
        fps_source = "CineRate"

    else:

        raise ValueError(
            "DICOM has no valid frame timing"
        )

    return {
        "path": str(path),
        "width": width,
        "height": height,
        "frame_count": frames,
        "samples_per_pixel": samples,
        "bits_allocated": bits,
        "bits_stored": int(ds.BitsStored),
        "photometric": str(
            ds.PhotometricInterpretation
        ),
        "transfer_syntax": str(uid),
        "compression": uid.name,
        "compressed": uid.is_compressed,
        "fps": float(fps),
        "fps_exact": str(fps),
        "fps_source": fps_source,
        "duration_estimated": frames / float(fps)
    }


def read_dicom_middle_frame(path):

    info = probe_dicom(path)

    index = info["frame_count"] // 2

    frame = pixel_array(
        path,
        index=index
    )

    if frame.ndim == 3 and frame.shape[-1] == 3:

        # DICOM RGB to OpenCV BGR
        frame = frame[..., ::-1]

    return np.ascontiguousarray(frame)


def validate_dicom_roi(roi, width, height):

    if roi is None:
        return 0, 0, width, height

    x, y, w, h = map(int, roi)

    if x < 0 or y < 0 or w <= 0 or h <= 0:
        raise ValueError("Invalid ROI")

    if x + w > width or y + h > height:
        raise ValueError("ROI exceeds image dimensions")

    return x, y, w, h


def export_dicom_ffv1(
    source,
    destination,
    roi=None,
    progress_callback=None
):

    source = Path(source)
    destination = Path(destination)

    if source.resolve() == destination.resolve():
        raise ValueError("Cannot overwrite source")

    if destination.exists():
        raise FileExistsError(destination)

    if destination.suffix.lower() != ".avi":
        raise ValueError("Destination must be AVI")

    info = probe_dicom(source)

    if info["bits_allocated"] != 8:
        raise ValueError(
            "Only 8-bit DICOM is supported initially"
        )

    samples = info["samples_per_pixel"]

    if samples not in (1, 3):
        raise ValueError(
            "Unsupported number of color components"
        )

    if info["photometric"] not in (
        "RGB",
        "YBR_FULL",
        "YBR_FULL_422",
        "MONOCHROME2"
    ):
        raise ValueError(
            "Unsupported photometric interpretation"
        )

    if info["transfer_syntax"] not in (
        "1.2.840.10008.1.2",
        "1.2.840.10008.1.2.1",
        "1.2.840.10008.1.2.4.50"
    ):
        raise ValueError(
            "Transfer syntax not supported in this version"
        )

    x, y, w, h = validate_dicom_roi(
        roi,
        info["width"],
        info["height"]
    )

    expected = info["frame_count"]

    input_format = (
        "rgb24" if samples == 3 else "gray"
    )

    output_format = (
        "bgr0" if samples == 3 else "gray"
    )

    expected_shape = (
        (info["height"], info["width"], 3)
        if samples == 3
        else (info["height"], info["width"])
    )

    with tempfile.TemporaryDirectory(
        dir=destination.parent
    ) as temp_dir:

        temporary = Path(temp_dir) / "encoded.avi"

        command = [
            "ffmpeg",
            "-hide_banner",
            "-loglevel", "error",
            "-n",
            "-f", "rawvideo",
            "-pixel_format", input_format,
            "-video_size", f"{w}x{h}",
            "-framerate", info["fps_exact"],
            "-i", "-",
            "-c:v", "ffv1",
            "-level", "3",
            "-pix_fmt", output_format,
            "-map_metadata", "-1",
            "-an",
            str(temporary)
        ]

        process = subprocess.Popen(
            command,
            stdin=subprocess.PIPE
        )

        source_hashes = []

        try:

            for frame in iter_pixels(source):

                if frame.shape != expected_shape:
                    raise RuntimeError(
                        f"Unexpected shape: {frame.shape}"
                    )

                if frame.dtype != np.uint8:
                    raise RuntimeError(
                        f"Unexpected dtype: {frame.dtype}"
                    )

                cropped = np.ascontiguousarray(
                    frame[y:y+h, x:x+w]
                )

                raw = cropped.tobytes()

                source_hashes.append(
                    hashlib.sha256(raw).hexdigest()
                )

                process.stdin.write(raw)

                if progress_callback:
                    progress_callback(
                        min(
                            0.9,
                            0.9 * len(source_hashes) / expected
                        )
                    )

            process.stdin.close()

            if process.wait() != 0:
                raise RuntimeError(
                    "FFmpeg encoding failed"
                )

        except BaseException:

            if process.poll() is None:
                process.kill()

            process.wait()
            raise

        hash_command = [
            "ffmpeg",
            "-v", "error",
            "-i", str(temporary),
            "-map", "0:v:0",
            "-vf", f"format={input_format}",
            "-fps_mode", "passthrough",
            "-f", "framehash",
            "-hash", "sha256",
            "-"
        ]

        result = subprocess.run(
            hash_command,
            capture_output=True,
            text=True,
            check=True
        )

        output_hashes = [
            line.split(",")[-1].strip()
            for line in result.stdout.splitlines()
            if line.strip()
            and line.strip()[0].isdigit()
        ]

        identical = sum(
            a == b for a, b in zip(
                source_hashes,
                output_hashes
            )
        )

        valid = (
            len(source_hashes) == expected
            and len(output_hashes) == expected
            and identical == expected
        )

        if not valid:
            raise RuntimeError(
                "DICOM pixel validation failed"
            )

        from native_video_processing import probe_video

        exported = probe_video(temporary)

        if (
            exported["width"] != w
            or exported["height"] != h
            or exported["frame_count"] != expected
            or exported["codec"] != "ffv1"
            or abs(exported["fps"] - info["fps"]) > 0.000001
        ):
            raise RuntimeError(
                "AVI output validation failed"
            )

        # Windows: rename does not overwrite existing files.
        os.rename(temporary, destination)

        exported["path"] = str(destination)

    if progress_callback:
        progress_callback(1.0)

    return {
        "original": info,
        "exported": exported,
        "output_path": str(destination),
        "roi": [x, y, w, h],
        "width": w,
        "height": h,
        "fps": exported["fps"],
        "codec": "ffv1",
        "source_frames": len(source_hashes),
        "output_frames": len(output_hashes),
        "identical_frames": identical,
        "color_preserved": samples == 3,
        "size_mib": round(
            destination.stat().st_size / 1024**2,
            2
        ),
        "valid": True
    }
