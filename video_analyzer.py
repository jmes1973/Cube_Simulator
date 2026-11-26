import json
import math
import shutil
import subprocess

from pathlib import Path
from fractions import Fraction
from dataclasses import dataclass, field, asdict

import pydicom


ROI_SIZE = 511
MAX_OPUS_INTERVALS = 32


@dataclass
class VideoAnalysisResult:
    filename: str
    container: str = ""
    codec: str = ""
    width: int = 0
    height: int = 0
    fps: float | None = None
    average_fps: float | None = None
    fps_source: str = ""
    declared_frames: int | None = None
    verified_frames: int | None = None
    duration_seconds: float | None = None
    duration_source: str = ""
    file_size_bytes: int = 0
    pixel_format: str = ""
    bit_depth: int | None = None
    roi_compatible: bool = False
    decode_verified: bool = False
    timing_mode: str = "No verificado"
    warnings: list[str] = field(default_factory=list)

    @property
    def frame_count(self):
        if self.verified_frames is not None:
            return self.verified_frames
        return self.declared_frames

    @property
    def file_size_mb(self):
        return self.file_size_bytes / 1_000_000

    def to_dict(self):
        data = asdict(self)
        data["frame_count"] = self.frame_count
        data["file_size_mb"] = round(self.file_size_mb, 3)
        return data


def _positive_float(value):
    try:
        result = float(value)
        if math.isfinite(result) and result > 0:
            return result
    except (ValueError, TypeError, OverflowError):
        pass
    return None


def _positive_int(value):
    try:
        result = int(value)
        if result > 0:
            return result
    except (ValueError, TypeError, OverflowError):
        pass
    return None


def _parse_rate(value):
    try:
        return _positive_float(Fraction(str(value)))
    except (ValueError, TypeError, ZeroDivisionError):
        return None


def _analyze_video(path, result):
    ffprobe = shutil.which("ffprobe")

    if ffprobe is None:
        raise RuntimeError("FFprobe no esta disponible en PATH.")

    command = [
        ffprobe,
        "-v", "error",
        "-select_streams", "v:0",
        "-show_streams",
        "-show_format",
        "-of", "json",
        str(path)
    ]

    completed = subprocess.run(
        command,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60
    )

    if completed.returncode != 0:
        raise RuntimeError("FFprobe no pudo analizar el archivo.")

    data = json.loads(completed.stdout)
    streams = data.get("streams", [])

    if not streams:
        raise RuntimeError("No se encontro una secuencia de video.")

    stream = streams[0]
    metadata = data.get("format", {})

    result.container = metadata.get(
        "format_name", path.suffix.lstrip(".")
    )

    result.codec = stream.get("codec_name", "Desconocido")
    result.width = _positive_int(stream.get("width")) or 0
    result.height = _positive_int(stream.get("height")) or 0

    result.fps = _parse_rate(stream.get("r_frame_rate"))
    result.average_fps = _parse_rate(
        stream.get("avg_frame_rate")
    )

    result.fps_source = "FFprobe: r_frame_rate"

    if result.fps is None:
        result.fps = result.average_fps
        result.fps_source = "FFprobe: avg_frame_rate"

    result.declared_frames = _positive_int(
        stream.get("nb_frames")
    )

    result.duration_seconds = _positive_float(
        stream.get("duration")
    )
    result.duration_source = "Metadatos del stream"

    if result.duration_seconds is None:
        result.duration_seconds = _positive_float(
            metadata.get("duration")
        )
        result.duration_source = "Metadatos del contenedor"

    if (
        result.duration_seconds is None
        and result.declared_frames
        and result.fps
    ):
        result.duration_seconds = (
            result.declared_frames / result.fps
        )
        result.duration_source = "Estimacion: frames / FPS"

    result.pixel_format = stream.get("pix_fmt", "")

    result.bit_depth = _positive_int(
        stream.get("bits_per_raw_sample")
    )

    if result.fps and result.average_fps:
        difference = abs(
            result.fps - result.average_fps
        ) / result.fps

        if difference > 0.01:
            result.warnings.append(
                "Diferencia entre FPS nominales y promedio. "
                "Revisar marcas temporales."
            )


def _analyze_dicom(path, result):
    ds = pydicom.dcmread(
        str(path),
        stop_before_pixels=True
    )

    result.container = "DICOM"

    syntax = getattr(
        ds.file_meta, "TransferSyntaxUID", None
    )

    result.codec = (
        syntax.name if syntax is not None
        else "Sintaxis de transferencia desconocida"
    )

    result.width = _positive_int(
        getattr(ds, "Columns", None)
    ) or 0

    result.height = _positive_int(
        getattr(ds, "Rows", None)
    ) or 0

    result.declared_frames = _positive_int(
        getattr(ds, "NumberOfFrames", 1)
    )

    result.pixel_format = str(
        getattr(ds, "PhotometricInterpretation", "")
    )

    result.bit_depth = _positive_int(
        getattr(ds, "BitsStored", None)
    )

    frame_time = _positive_float(
        getattr(ds, "FrameTime", None)
    )

    cine_rate = _positive_float(
        getattr(ds, "CineRate", None)
    )

    vector = getattr(ds, "FrameTimeVector", None)

    if vector is not None:
        result.timing_mode = "FrameTimeVector presente"
        result.warnings.append(
            "Revisar intervalos temporales individuales "
            "antes de asumir FPS constantes."
        )

    if frame_time:
        result.fps = 1000.0 / frame_time
        result.fps_source = "DICOM FrameTime"

    elif cine_rate:
        result.fps = cine_rate
        result.fps_source = "DICOM CineRate"

    else:
        result.warnings.append(
            "DICOM sin frecuencia temporal identificada."
        )

    if frame_time and cine_rate:
        difference = abs(
            result.fps - cine_rate
        ) / result.fps

        if difference > 0.01:
            result.warnings.append(
                "FrameTime y CineRate no coinciden."
            )

    if result.fps and result.declared_frames:
        result.duration_seconds = (
            result.declared_frames / result.fps
        )
        result.duration_source = "Estimacion: frames / FPS"


def analyze_video(path):
    path = Path(path)

    if not path.is_file():
        raise FileNotFoundError("Archivo no encontrado.")

    result = VideoAnalysisResult(
        filename=path.name,
        file_size_bytes=path.stat().st_size
    )

    suffix = path.suffix.lower()

    if suffix in (".dcm", ".dicom", ""):
        _analyze_dicom(path, result)

    elif suffix in (".avi", ".mp4", ".mov", ".wmv", ".mkv"):
        _analyze_video(path, result)

    else:
        raise ValueError("Formato de archivo no soportado.")

    result.roi_compatible = (
        result.width >= ROI_SIZE
        and result.height >= ROI_SIZE
    )

    if not result.roi_compatible:
        result.warnings.append(
            "Dimensiones insuficientes para ROI nativo 511x511."
        )

    if result.declared_frames is None:
        result.warnings.append(
            "Cantidad de fotogramas no disponible en metadatos."
        )

    elif result.declared_frames < 2:
        result.warnings.append(
            "Secuencia insuficiente para generar OPUS 4D."
        )

    if result.fps is None:
        result.warnings.append(
            "FPS no determinados. Requiere revision."
        )

    return result


def estimate_opus_data_bytes(frames, intervals, pingpong=False):
    if frames < 2:
        raise ValueError("Se requieren al menos dos fotogramas.")

    if not 2 <= intervals <= MAX_OPUS_INTERVALS:
        raise ValueError("Intervalos permitidos: 2 a 32.")

    effective_frames = (
        2 * frames - 2 if pingpong else frames
    )

    if intervals > effective_frames:
        raise ValueError(
            "Intervalos superiores a fotogramas disponibles."
        )

    return ROI_SIZE * ROI_SIZE * effective_frames * intervals



@dataclass
class DeepVideoAnalysisResult:
    metadata: VideoAnalysisResult
    ffmpeg_frames: int | None = None
    opencv_frames: int | None = None
    ffmpeg_decode_ok: bool = False
    opencv_decode_ok: bool = False
    frame_counts_match: bool | None = None
    sha256: str = ""
    processing_seconds: float = 0.0
    errors: list[str] = field(default_factory=list)

    def to_dict(self):
        data = asdict(self)
        data["metadata"] = self.metadata.to_dict()
        return data


def calculate_sha256(path):
    import hashlib

    digest = hashlib.sha256()

    with open(path, "rb") as file:
        for block in iter(
            lambda: file.read(1024 * 1024), b""
        ):
            digest.update(block)

    return digest.hexdigest()


def verify_ffmpeg_decode(path):
    ffmpeg = shutil.which("ffmpeg")

    if ffmpeg is None:
        raise RuntimeError("FFmpeg no disponible.")

    command = [
        ffmpeg,
        "-hide_banner",
        "-loglevel", "error",
        "-nostdin",
        "-xerror",
        "-err_detect", "explode",
        "-i", str(path),
        "-map", "0:v:0",
        "-an", "-sn", "-dn",
        "-fps_mode", "passthrough",
        "-progress", "pipe:1",
        "-nostats",
        "-f", "null", "-"
    ]

    completed = subprocess.run(
        command,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=300
    )

    frames = None

    for line in completed.stdout.splitlines():
        if line.startswith("frame="):
            frames = _positive_int(
                line.split("=", 1)[1].strip()
            )

    success = (
        completed.returncode == 0
        and frames is not None
        and "progress=end" in completed.stdout
    )

    return frames, success, completed.stderr.strip()


def verify_opencv_decode(path):
    import cv2

    cap = cv2.VideoCapture(str(path))

    if not cap.isOpened():
        cap.release()
        return 0, False, "OpenCV no pudo abrir el archivo."

    count = 0
    error = ""

    try:
        while True:
            success, frame = cap.read()

            if not success:
                break

            if frame is None or frame.size == 0:
                error = "Fotograma vacio."
                break

            count += 1

    except Exception as exc:
        error = str(exc)

    finally:
        cap.release()

    return count, count > 0 and not error, error


def analyze_video_deep(path, include_hash=True):
    import time

    start = time.perf_counter()
    path = Path(path)

    if path.suffix.lower() not in (".avi", ".mp4"):
        raise ValueError(
            "Analisis profundo V2: solo AVI y MP4."
        )

    metadata = analyze_video(path)
    result = DeepVideoAnalysisResult(metadata=metadata)

    try:
        frames, success, error = verify_ffmpeg_decode(path)

        result.ffmpeg_frames = frames
        result.ffmpeg_decode_ok = success

        if error:
            result.errors.append(f"FFmpeg: {error}")

    except Exception as exc:
        result.errors.append(f"FFmpeg: {exc}")

    try:
        frames, success, error = verify_opencv_decode(path)

        result.opencv_frames = frames
        result.opencv_decode_ok = success

        if error:
            result.errors.append(f"OpenCV: {error}")

    except Exception as exc:
        result.errors.append(f"OpenCV: {exc}")

    if result.ffmpeg_decode_ok:
        metadata.verified_frames = result.ffmpeg_frames
        metadata.decode_verified = True

    if (
        result.ffmpeg_frames is not None
        and result.opencv_frames is not None
    ):
        result.frame_counts_match = (
            result.ffmpeg_frames == result.opencv_frames
        )

        if not result.frame_counts_match:
            metadata.warnings.append(
                "FFmpeg y OpenCV entregan conteos diferentes."
            )
            result.opencv_decode_ok = False

    if (
        metadata.declared_frames is not None
        and metadata.verified_frames is not None
        and metadata.declared_frames != metadata.verified_frames
    ):
        metadata.warnings.append(
            "Los fotogramas declarados no coinciden "
            "con los fotogramas verificados."
        )

    if include_hash:
        try:
            result.sha256 = calculate_sha256(path)
        except Exception as exc:
            result.errors.append(f"SHA256: {exc}")

    result.processing_seconds = round(
        time.perf_counter() - start, 3
    )

    return result


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(
        description="Analizador de archivos ecograficos"
    )

    parser.add_argument("file")
    args = parser.parse_args()

    result = analyze_video(args.file)

    print(json.dumps(
        result.to_dict(),
        indent=4,
        ensure_ascii=True
    ))
