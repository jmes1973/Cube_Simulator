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



@dataclass
class VideoTimingResult:
    filename: str
    time_base: str = ""
    nominal_fps: float | None = None
    average_fps: float | None = None
    effective_fps: float | None = None

    total_frames: int = 0
    valid_timestamps: int = 0
    missing_timestamps: int = 0

    repeated_timestamps: int = 0
    backward_timestamps: int = 0
    timestamp_fallbacks: int = 0

    first_timestamp: float | None = None
    last_timestamp: float | None = None
    presentation_span_seconds: float | None = None

    min_delta_ms: float | None = None
    max_delta_ms: float | None = None
    median_delta_ms: float | None = None
    mean_delta_ms: float | None = None
    tolerance_ms: float | None = None

    timing_mode: str = "NO VERIFICADO"
    expected_frames: int | None = None
    frame_count_matches: bool | None = None

    irregular_intervals: list[int] = field(default_factory=list)
    temporal_gaps: list[int] = field(default_factory=list)
    timestamps_seconds: list[float | None] = field(default_factory=list)

    warnings: list[str] = field(default_factory=list)

    timestamp_ticks: list[int | None] = field(
        default_factory=list
    )

    delta_ticks: list[int | None] = field(
        default_factory=list
    )

    delta_seconds: list[float | None] = field(
        default_factory=list
    )
    def to_dict(self):
        return asdict(self)


# ============================================================
# V3.5.4b.4a - Exact temporal interval resolution
# ============================================================

def _resolve_timing_deltas(
    timing: VideoTimingResult
) -> list[float]:
    """
    Resolve positive temporal intervals from original ticks.
    Legacy objects retain timestamp subtraction.
    Incomplete exact information is rejected.
    """

    if not isinstance(timing, VideoTimingResult):
        raise TypeError("PT: Invalid timing object.")

    timestamps = timing.timestamps_seconds
    ticks = timing.timestamp_ticks
    tick_deltas = timing.delta_ticks
    second_deltas = timing.delta_seconds

    if not all(
        isinstance(values, list)
        for values in (
            timestamps,
            ticks,
            tick_deltas,
            second_deltas
        )
    ):
        raise ValueError("PT: Invalid temporal lists.")

    count = timing.total_frames

    if (
        type(count) is not int
        or count < 2
        or len(timestamps) != count
    ):
        raise ValueError("PT: Invalid timestamp count.")

    if (
        timing.missing_timestamps != 0
        or timing.repeated_timestamps != 0
        or timing.backward_timestamps != 0
        or timing.frame_count_matches is False
    ):
        raise ValueError("PT: Invalid temporal sequence.")

    def valid_number(value):

        return (
            isinstance(
                value,
                (int, float, np.integer, np.floating)
            )
            and not isinstance(value, (bool, np.bool_))
            and math.isfinite(float(value))
        )

    if not all(valid_number(t) for t in timestamps):
        raise ValueError("PT: Invalid timestamps.")

    if not all(
        b > a
        for a, b in zip(timestamps, timestamps[1:])
    ):
        raise ValueError("PT: Non-increasing timestamps.")

    # Compatibility with legacy timing objects.
    if not ticks and not tick_deltas and not second_deltas:

        deltas = [
            float(b) - float(a)
            for a, b in zip(timestamps, timestamps[1:])
        ]

        if not all(
            math.isfinite(d) and d > 0
            for d in deltas
        ):
            raise ValueError("PT: Invalid legacy intervals.")

        return deltas

    # Exact information must be complete.
    if (
        len(ticks) != count
        or len(tick_deltas) != count - 1
        or len(second_deltas) != count - 1
    ):
        raise ValueError("PT: Incomplete exact information.")

    try:
        time_base = Fraction(timing.time_base)
    except (ValueError, TypeError, ZeroDivisionError) as exc:
        raise ValueError("PT: Invalid time base.") from exc

    if time_base <= 0:
        raise ValueError("PT: Non-positive time base.")

    for index, tick in enumerate(ticks):

        if type(tick) is not int:
            raise ValueError("PT: Invalid timestamp tick.")

        expected = float(tick * time_base)

        if (
            not math.isfinite(expected)
            or float(timestamps[index]) != expected
        ):
            raise ValueError("PT: Timestamp tick mismatch.")

    resolved = []

    for index in range(count - 1):

        expected_ticks = ticks[index + 1] - ticks[index]

        if (
            type(tick_deltas[index]) is not int
            or tick_deltas[index] != expected_ticks
            or expected_ticks <= 0
        ):
            raise ValueError("PT: Invalid tick interval.")

        expected_seconds = float(
            expected_ticks * time_base
        )

        observed_seconds = second_deltas[index]

        if (
            not valid_number(observed_seconds)
            or not math.isfinite(expected_seconds)
            or expected_seconds <= 0
            or float(observed_seconds) != expected_seconds
        ):
            raise ValueError("PT: Exact interval mismatch.")

        resolved.append(expected_seconds)

    return resolved
def analyze_video_timing(path, expected_frames=None):
    from statistics import median, mean

    path = Path(path)

    if not path.is_file():
        raise FileNotFoundError("Archivo no encontrado.")

    if path.suffix.lower() not in (".avi", ".mp4"):
        raise ValueError("Analisis temporal: solo AVI y MP4.")

    ffprobe = shutil.which("ffprobe")

    if ffprobe is None:
        raise RuntimeError("FFprobe no disponible.")

    command = [
        ffprobe,
        "-v", "error",
        "-select_streams", "v:0",
        "-show_streams",
        "-show_frames",
        "-show_entries",
        (
            "stream=time_base,r_frame_rate,avg_frame_rate:"
            "frame=pts,best_effort_timestamp,duration"
        ),
        "-of", "json",
        str(path)
    ]

    completed = subprocess.run(
        command,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=300
    )

    if completed.returncode != 0 or completed.stderr.strip():
        raise RuntimeError(
            "Error al extraer timestamps: "
            + completed.stderr.strip()[-500:]
        )

    data = json.loads(completed.stdout)
    streams = data.get("streams", [])
    frames = data.get("frames", [])

    if not streams:
        raise RuntimeError("Stream de video no encontrado.")

    if not frames:
        raise RuntimeError("No se encontraron fotogramas.")

    stream = streams[0]

    time_base = Fraction(stream["time_base"])

    if time_base <= 0:
        raise RuntimeError("Time Base invalida.")

    result = VideoTimingResult(
        filename=path.name,
        time_base=str(time_base),
        nominal_fps=_parse_rate(
            stream.get("r_frame_rate")
        ),
        average_fps=_parse_rate(
            stream.get("avg_frame_rate")
        ),
        total_frames=len(frames),
        expected_frames=expected_frames
    )

    ticks = []

    for frame in frames:

        value = frame.get("best_effort_timestamp")

        if value is None or value == "N/A":
            value = frame.get("pts")

            if value is not None and value != "N/A":
                result.timestamp_fallbacks += 1

        try:
            ticks.append(int(value))

        except (ValueError, TypeError):
            ticks.append(None)

    result.timestamps_seconds = [
        float(t * time_base) if t is not None else None
        for t in ticks
    ]

    # Preserve original temporal information.
    result.timestamp_ticks = list(ticks)

    result.delta_ticks = [
        current - previous
        if previous is not None and current is not None
        else None
        for previous, current in zip(ticks, ticks[1:])
    ]

    result.delta_seconds = [
        float(delta * time_base)
        if delta is not None
        else None
        for delta in result.delta_ticks
    ]
    valid = [t for t in ticks if t is not None]

    result.valid_timestamps = len(valid)
    result.missing_timestamps = len(ticks) - len(valid)

    if expected_frames is not None:
        result.frame_count_matches = (
            len(frames) == expected_frames
        )

        if not result.frame_count_matches:
            result.warnings.append(
                "Conteo temporal diferente al conteo verificado."
            )

    if valid:
        result.first_timestamp = float(
            valid[0] * time_base
        )

        result.last_timestamp = float(
            valid[-1] * time_base
        )

    positive_deltas = []

    for index in range(1, len(ticks)):

        previous = ticks[index - 1]
        current = ticks[index]

        if previous is None or current is None:
            continue

        delta = current - previous

        if delta == 0:
            result.repeated_timestamps += 1

        elif delta < 0:
            result.backward_timestamps += 1

        else:
            positive_deltas.append((index, delta))

    if result.missing_timestamps:
        result.warnings.append(
            "Existen timestamps ausentes."
        )

    if result.repeated_timestamps:
        result.warnings.append(
            "Existen timestamps repetidos."
        )

    if result.backward_timestamps:
        result.warnings.append(
            "Existen timestamps regresivos."
        )

    if not positive_deltas:
        result.timing_mode = "INDETERMINADO"
        return result

    values = [d for _, d in positive_deltas]

    median_ticks = median(values)

    ms_per_tick = float(time_base * 1000)

    result.min_delta_ms = min(values) * ms_per_tick
    result.max_delta_ms = max(values) * ms_per_tick
    result.median_delta_ms = median_ticks * ms_per_tick
    result.mean_delta_ms = mean(values) * ms_per_tick

    # Tolerancia relativa inicial del 1%.
    # Solo se admite un tick de tolerancia adicional
    # cuando la cuantizacion temporal es suficientemente fina.

    tolerance_ticks = median_ticks * 0.01

    if median_ticks >= 10:
        tolerance_ticks = max(1.0, tolerance_ticks)

    result.tolerance_ms = (
        tolerance_ticks * ms_per_tick
    )

    for index, delta in positive_deltas:

        if abs(delta - median_ticks) > tolerance_ticks:
            result.irregular_intervals.append(index)

        if delta >= median_ticks * 1.5:
            result.temporal_gaps.append(index)

    if (
        len(ticks) >= 2
        and result.missing_timestamps == 0
        and result.repeated_timestamps == 0
        and result.backward_timestamps == 0
    ):

        span = (ticks[-1] - ticks[0]) * time_base

        if span > 0:

            result.presentation_span_seconds = float(span)

            result.effective_fps = float(
                Fraction(len(ticks) - 1, 1) / span
            )

    if (
        result.missing_timestamps
        or result.repeated_timestamps
        or result.backward_timestamps
        or result.frame_count_matches is False
    ):
        result.timing_mode = "ANOMALIAS TEMPORALES"

    elif len(positive_deltas) < 2:
        result.timing_mode = "INDETERMINADO"

    elif result.irregular_intervals:
        result.timing_mode = "VFR O IRREGULAR"

    else:
        result.timing_mode = "CFR"

    if result.temporal_gaps:
        result.warnings.append(
            "Se detectaron posibles saltos temporales."
        )

    return result



@dataclass
class IdenticalFrameRun:
    start_frame: int
    end_frame: int
    frame_count: int
    redundant_frames: int

    start_timestamp: float | None = None
    end_timestamp: float | None = None
    presentation_span_seconds: float | None = None


@dataclass
class ExactDuplicateAnalysisResult:
    filename: str

    total_frames: int = 0
    comparisons: int = 0

    expected_frames: int | None = None
    frame_count_matches: bool | None = None

    redundant_frames: int = 0
    redundant_percentage: float = 0.0

    identical_runs_count: int = 0
    frames_in_identical_runs: int = 0
    longest_run_frames: int = 0

    decode_completed: bool = False
    timing_available: bool = False
    processing_seconds: float = 0.0

    duplicate_indices: list[int] = field(
        default_factory=list
    )

    identical_runs: list[IdenticalFrameRun] = field(
        default_factory=list
    )

    warnings: list[str] = field(
        default_factory=list
    )

    errors: list[str] = field(
        default_factory=list
    )

    def to_dict(self):
        return asdict(self)


def analyze_exact_duplicates(
    path,
    expected_frames=None,
    timing=None
):
    import time
    import cv2
    import numpy as np

    start = time.perf_counter()

    path = Path(path)

    if not path.is_file():
        raise FileNotFoundError("Archivo no encontrado.")

    if path.suffix.lower() not in (".avi", ".mp4"):
        raise ValueError(
            "Analisis V3.2: solo AVI y MP4."
        )

    result = ExactDuplicateAnalysisResult(
        filename=path.name,
        expected_frames=expected_frames
    )

    cap = cv2.VideoCapture(str(path))

    if not cap.isOpened():
        cap.release()
        raise RuntimeError(
            "OpenCV no pudo abrir el archivo."
        )

    previous = None
    run_start = None

    def register_run(first, last):

        count = last - first + 1

        if count < 2:
            return

        result.identical_runs.append(
            IdenticalFrameRun(
                start_frame=first,
                end_frame=last,
                frame_count=count,
                redundant_frames=count - 1
            )
        )

    try:

        while True:

            success, frame = cap.read()

            if not success:
                result.decode_completed = True
                break

            if frame is None or frame.size == 0:
                result.errors.append(
                    "Fotograma vacio durante la lectura."
                )
                break

            index = result.total_frames

            if previous is not None:

                result.comparisons += 1

                identical = (
                    frame.shape == previous.shape
                    and frame.dtype == previous.dtype
                    and np.array_equal(frame, previous)
                )

                if identical:

                    result.redundant_frames += 1

                    result.duplicate_indices.append(
                        index
                    )

                    if run_start is None:
                        run_start = index - 1

                elif run_start is not None:

                    register_run(
                        run_start,
                        index - 1
                    )

                    run_start = None

            previous = frame.copy()

            result.total_frames += 1

    except Exception as exc:

        result.errors.append(str(exc))

    finally:

        cap.release()

    # Registrar una secuencia identica que llegue
    # hasta el ultimo fotograma del video.

    if run_start is not None:

        register_run(
            run_start,
            result.total_frames - 1
        )

    if result.total_frames == 0:

        result.decode_completed = False

        result.errors.append(
            "No se decodificaron fotogramas."
        )

    if expected_frames is not None:

        result.frame_count_matches = (
            result.total_frames == expected_frames
        )

        if not result.frame_count_matches:

            result.decode_completed = False

            result.warnings.append(
                "Conteo diferente al previamente verificado."
            )

    if result.total_frames:

        result.redundant_percentage = (
            100.0
            * result.redundant_frames
            / result.total_frames
        )

    result.identical_runs_count = len(
        result.identical_runs
    )

    result.frames_in_identical_runs = sum(
        run.frame_count
        for run in result.identical_runs
    )

    result.longest_run_frames = max(
        (
            run.frame_count
            for run in result.identical_runs
        ),
        default=0
    )

    # Asociar los segmentos con timestamps de V3.1
    # solamente cuando los conteos son compatibles.

    if timing is not None:

        timestamps = timing.timestamps_seconds

        if (
            timing.filename == path.name
            and len(timestamps) == result.total_frames
            and timing.missing_timestamps == 0
            and timing.backward_timestamps == 0
            and timing.repeated_timestamps == 0
            and result.decode_completed
        ):

            result.timing_available = True

            for run in result.identical_runs:

                run.start_timestamp = timestamps[
                    run.start_frame
                ]

                run.end_timestamp = timestamps[
                    run.end_frame
                ]

                run.presentation_span_seconds = (
                    run.end_timestamp
                    - run.start_timestamp
                )

        else:

            result.warnings.append(
                "No fue posible asociar timestamps "
                "de forma consistente."
            )

    if result.redundant_frames:

        result.warnings.append(
            "Se detectaron fotogramas "
            "consecutivos exactamente identicos."
        )

    result.processing_seconds = round(
        time.perf_counter() - start,
        3
    )

    return result




@dataclass
class VisualDifferenceAnalysisResult:

    filename: str

    total_frames: int = 0
    comparisons: int = 0

    expected_frames: int | None = None
    frame_count_matches: bool | None = None

    source_width: int = 0
    source_height: int = 0

    analysis_width: int = 0
    analysis_height: int = 0

    roi: tuple[int, int, int, int] | None = None

    mae_min: float | None = None
    mae_max: float | None = None
    mae_mean: float | None = None
    mae_median: float | None = None
    mae_std: float | None = None
    mae_mad: float | None = None

    mae_p90: float | None = None
    mae_p95: float | None = None
    mae_p99: float | None = None

    mae_max_frame: int | None = None
    mae_mean_percentage: float | None = None

    zero_difference_pairs: int = 0

    decode_completed: bool = False
    timing_available: bool = False

    processing_seconds: float = 0.0

    mae_values: list[float] = field(
        default_factory=list
    )

    frame_indices: list[int] = field(
        default_factory=list
    )

    timestamps_seconds: list[float] = field(
        default_factory=list
    )

    warnings: list[str] = field(
        default_factory=list
    )

    errors: list[str] = field(
        default_factory=list
    )

    def to_dict(self):
        return asdict(self)


def analyze_visual_differences(
    path,
    expected_frames=None,
    timing=None,
    roi=None
):

    import time
    import cv2
    import numpy as np

    start = time.perf_counter()

    path = Path(path)

    if not path.is_file():
        raise FileNotFoundError("Archivo no encontrado.")

    if path.suffix.lower() not in (".avi", ".mp4"):
        raise ValueError("V3.3: solo AVI y MP4.")

    if roi is not None:

        if len(roi) != 4:
            raise ValueError("ROI requiere x, y, ancho y alto.")

        if not all(isinstance(v, int) for v in roi):
            raise ValueError("ROI requiere valores enteros.")

        x, y, w, h = roi

        if x < 0 or y < 0 or w <= 0 or h <= 0:
            raise ValueError("ROI invalido.")

    result = VisualDifferenceAnalysisResult(
        filename=path.name,
        expected_frames=expected_frames,
        roi=roi
    )

    cap = cv2.VideoCapture(str(path))

    if not cap.isOpened():

        cap.release()

        raise RuntimeError(
            "OpenCV no pudo abrir el archivo."
        )

    previous = None

    try:

        while True:

            success, frame = cap.read()

            if not success:

                result.decode_completed = True
                break

            if frame is None or frame.size == 0:

                raise RuntimeError("Fotograma vacio.")

            if frame.dtype != np.uint8:

                raise RuntimeError(
                    "Se esperaba una imagen de 8 bits."
                )

            height, width = frame.shape[:2]

            if result.total_frames == 0:

                result.source_width = width
                result.source_height = height

            elif (
                width != result.source_width
                or height != result.source_height
            ):

                raise RuntimeError(
                    "Cambio de dimensiones durante la lectura."
                )

            if roi is not None:

                x, y, w, h = roi

                if x + w > width or y + h > height:

                    raise ValueError(
                        "ROI fuera de los limites de imagen."
                    )

                frame = frame[y:y+h, x:x+w]

            if frame.ndim == 2:

                gray = frame

            elif frame.ndim == 3 and frame.shape[2] == 3:

                gray = cv2.cvtColor(
                    frame,
                    cv2.COLOR_BGR2GRAY
                )

            elif frame.ndim == 3 and frame.shape[2] == 4:

                gray = cv2.cvtColor(
                    frame,
                    cv2.COLOR_BGRA2GRAY
                )

            else:

                raise RuntimeError(
                    "Formato de imagen no soportado."
                )

            result.analysis_height = gray.shape[0]
            result.analysis_width = gray.shape[1]

            index = result.total_frames

            if previous is not None:

                difference = cv2.absdiff(
                    gray,
                    previous
                )

                mae = float(
                    cv2.mean(difference)[0]
                )

                result.mae_values.append(mae)
                result.frame_indices.append(index)

                result.comparisons += 1

                if mae == 0.0:

                    result.zero_difference_pairs += 1

            previous = gray.copy()

            result.total_frames += 1

    except Exception as exc:

        result.decode_completed = False
        result.errors.append(str(exc))

    finally:

        cap.release()

    if result.total_frames < 2:

        result.decode_completed = False

        result.errors.append(
            "Fotogramas insuficientes para comparar."
        )

    if expected_frames is not None:

        result.frame_count_matches = (
            result.total_frames == expected_frames
        )

        if not result.frame_count_matches:

            result.decode_completed = False

            result.warnings.append(
                "Conteo diferente al previamente verificado."
            )

    if result.mae_values:

        values = np.asarray(
            result.mae_values,
            dtype=np.float64
        )

        median = float(np.median(values))

        result.mae_min = float(np.min(values))
        result.mae_max = float(np.max(values))
        result.mae_mean = float(np.mean(values))
        result.mae_median = median
        result.mae_std = float(np.std(values))

        result.mae_mad = float(
            np.median(np.abs(values - median))
        )

        result.mae_p90 = float(np.percentile(values, 90))
        result.mae_p95 = float(np.percentile(values, 95))
        result.mae_p99 = float(np.percentile(values, 99))

        result.mae_max_frame = result.frame_indices[
            int(np.argmax(values))
        ]

        result.mae_mean_percentage = (
            result.mae_mean / 255.0 * 100.0
        )

    if timing is not None:

        timestamps = timing.timestamps_seconds

        if (
            timing.filename == path.name
            and len(timestamps) == result.total_frames
            and all(t is not None for t in timestamps)
            and timing.backward_timestamps == 0
            and timing.repeated_timestamps == 0
            and result.decode_completed
        ):

            result.timing_available = True

            result.timestamps_seconds = [
                timestamps[index]
                for index in result.frame_indices
            ]

        else:

            result.warnings.append(
                "No fue posible asociar timestamps."
            )

    result.processing_seconds = round(
        time.perf_counter() - start,
        3
    )

    return result




# ============================================================
# V3.4 - Adaptive visual discontinuity analysis
# ============================================================

@dataclass
class VisualDiscontinuityEvent:

    previous_frame: int
    current_frame: int

    mae: float
    mae_excess: float

    robust_z: float | None
    severity: str

    timestamp_seconds: float | None = None
    delta_ms: float | None = None

    temporal_gap: bool = False


@dataclass
class VisualDiscontinuityGroup:

    start_frame: int
    end_frame: int

    event_count: int

    peak_frame: int
    peak_mae: float
    peak_robust_z: float | None

    severity: str

    start_timestamp: float | None = None
    end_timestamp: float | None = None

    temporal_gap_count: int = 0

    event_indices: list[int] = field(default_factory=list)


@dataclass
class VisualDiscontinuityAnalysisResult:

    filename: str

    total_frames: int = 0
    comparisons: int = 0

    roi: tuple[int, int, int, int] | None = None

    mae_median: float | None = None
    mae_mad: float | None = None

    moderate_threshold: float = 3.5
    high_threshold: float = 5.0
    very_high_threshold: float = 6.0

    minimum_mae_excess: float = 0.0

    statistical_method: str = ""

    candidate_count: int = 0
    candidate_percentage: float = 0.0

    moderate_count: int = 0
    high_count: int = 0
    very_high_count: int = 0
    unclassified_count: int = 0

    group_count: int = 0

    temporal_gap_indices: list[int] = field(
        default_factory=list
    )

    visual_temporal_overlap_count: int = 0

    timing_available: bool = False

    processing_seconds: float = 0.0

    events: list[VisualDiscontinuityEvent] = field(
        default_factory=list
    )

    groups: list[VisualDiscontinuityGroup] = field(
        default_factory=list
    )

    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def to_dict(self):
        return asdict(self)


def analyze_visual_discontinuities(
    visual: VisualDifferenceAnalysisResult,
    timing: VideoTimingResult | None = None,
    moderate_threshold: float = 3.5,
    high_threshold: float = 5.0,
    very_high_threshold: float = 6.0,
    minimum_mae_excess: float = 0.0
) -> VisualDiscontinuityAnalysisResult:

    import math
    import time
    import numpy as np

    start = time.perf_counter()

    parameters = [
        moderate_threshold,
        high_threshold,
        very_high_threshold,
        minimum_mae_excess
    ]

    if not all(math.isfinite(v) for v in parameters):
        raise ValueError("Parametros no finitos.")

    if not (
        0 < moderate_threshold
        < high_threshold
        < very_high_threshold
    ):
        raise ValueError("Orden de umbrales incorrecto.")

    if not 0 <= minimum_mae_excess <= 255:
        raise ValueError("Exceso MAE fuera de rango.")

    result = VisualDiscontinuityAnalysisResult(
        filename=visual.filename,
        total_frames=visual.total_frames,
        comparisons=visual.comparisons,
        roi=visual.roi,
        moderate_threshold=moderate_threshold,
        high_threshold=high_threshold,
        very_high_threshold=very_high_threshold,
        minimum_mae_excess=minimum_mae_excess
    )

    def finish():

        result.processing_seconds = round(
            time.perf_counter() - start,
            6
        )

        return result

    if visual.errors or not visual.decode_completed:

        result.errors.append(
            "El analisis visual V3.3 no es valido."
        )

        return finish()

    if not (
        visual.comparisons
        == visual.total_frames - 1
        == len(visual.mae_values)
        == len(visual.frame_indices)
    ):

        result.errors.append(
            "Perfil MAE inconsistente."
        )

        return finish()

    if visual.frame_indices != list(
        range(1, visual.total_frames)
    ):

        result.errors.append(
            "Indices de fotogramas inconsistentes."
        )

        return finish()

    if not visual.mae_values:

        result.errors.append(
            "No existen comparaciones MAE."
        )

        return finish()

    values = np.asarray(
        visual.mae_values,
        dtype=np.float64
    )

    if not (
        np.all(np.isfinite(values))
        and np.all(values >= 0)
        and np.all(values <= 255)
    ):

        result.errors.append(
            "Valores MAE invalidos."
        )

        return finish()

    median = float(np.median(values))

    mad = float(
        np.median(np.abs(values - median))
    )

    result.mae_median = median
    result.mae_mad = mad

    if mad > 0:

        result.statistical_method = "ROBUST_Z"

    else:

        result.statistical_method = "ZERO_MAD_FALLBACK"

        result.warnings.append(
            "MAD igual a cero. "
            "Los cambios positivos no tienen Z robusto."
        )

    timestamps = None
    timing_deltas = None
    gaps = set()

    if timing is not None:

        candidate_timestamps = timing.timestamps_seconds

        valid_timing = (
            timing.filename == visual.filename
            and len(candidate_timestamps)
            == visual.total_frames
            and all(
                t is not None and math.isfinite(t)
                for t in candidate_timestamps
            )
            and timing.backward_timestamps == 0
            and timing.repeated_timestamps == 0
            and all(
                b > a
                for a, b in zip(
                    candidate_timestamps,
                    candidate_timestamps[1:]
                )
            )
        )

        if valid_timing:
            try:
                timing_deltas = _resolve_timing_deltas(timing)
            except (ValueError, TypeError, OverflowError):
                valid_timing = False
        if valid_timing:

            timestamps = candidate_timestamps

            result.timing_available = True

            gaps = {
                index
                for index in timing.temporal_gaps
                if 1 <= index < visual.total_frames
            }

            result.temporal_gap_indices = sorted(gaps)

        else:

            result.warnings.append(
                "No fue posible asociar timestamps."
            )

    elif (
        visual.timing_available
        and len(visual.timestamps_seconds)
        == visual.comparisons
        and all(
            t is not None and math.isfinite(t)
            for t in visual.timestamps_seconds
        )
        and all(
            b > a
            for a, b in zip(
                visual.timestamps_seconds,
                visual.timestamps_seconds[1:]
            )
        )
    ):

        result.timing_available = True

        result.warnings.append(
            "Timestamps parciales heredados de V3.3. "
            "Saltos temporales no evaluados."
        )

    severity_rank = {
        "MODERATE": 1,
        "HIGH": 2,
        "VERY_HIGH": 3,
        "UNCLASSIFIED": 0
    }

    for index, mae in zip(
        visual.frame_indices,
        visual.mae_values
    ):

        mae = float(mae)

        excess = mae - median

        if excess <= 0:
            continue

        if excess < minimum_mae_excess:
            continue

        if mad > 0:

            z = 0.6745 * excess / mad

            if z <= moderate_threshold:
                continue

            if z > very_high_threshold:

                severity = "VERY_HIGH"
                result.very_high_count += 1

            elif z > high_threshold:

                severity = "HIGH"
                result.high_count += 1

            else:

                severity = "MODERATE"
                result.moderate_count += 1

        else:

            z = None
            severity = "UNCLASSIFIED"
            result.unclassified_count += 1

        timestamp = None
        delta_ms = None

        if timestamps is not None:

            timestamp = timestamps[index]

            delta_ms = 1000 * (
                timing_deltas[index - 1]
                if timing_deltas is not None
                else timestamps[index] - timestamps[index - 1]
            )

        elif result.timing_available:

            timestamp = visual.timestamps_seconds[
                index - 1
            ]

            if index > 1:

                delta_ms = 1000 * (
                    timestamp
                    - visual.timestamps_seconds[
                        index - 2
                    ]
                )

        event = VisualDiscontinuityEvent(
            previous_frame=index - 1,
            current_frame=index,
            mae=mae,
            mae_excess=excess,
            robust_z=z,
            severity=severity,
            timestamp_seconds=timestamp,
            delta_ms=delta_ms,
            temporal_gap=index in gaps
        )

        result.events.append(event)

    result.candidate_count = len(result.events)

    result.candidate_percentage = (
        100 * result.candidate_count
        / result.comparisons
    )

    result.visual_temporal_overlap_count = sum(
        event.temporal_gap
        for event in result.events
    )

    def create_group(events):

        peak = max(
            events,
            key=lambda event: event.mae
        )

        first = events[0]
        last = events[-1]

        start_timestamp = None

        if timestamps is not None:

            start_timestamp = timestamps[
                first.previous_frame
            ]

        elif (
            result.timing_available
            and first.previous_frame > 0
        ):

            start_timestamp = visual.timestamps_seconds[
                first.previous_frame - 1
            ]

        severity = max(
            events,
            key=lambda event: severity_rank[
                event.severity
            ]
        ).severity

        return VisualDiscontinuityGroup(
            start_frame=first.previous_frame,
            end_frame=last.current_frame,
            event_count=len(events),
            peak_frame=peak.current_frame,
            peak_mae=peak.mae,
            peak_robust_z=peak.robust_z,
            severity=severity,
            start_timestamp=start_timestamp,
            end_timestamp=last.timestamp_seconds,
            temporal_gap_count=sum(
                event.temporal_gap
                for event in events
            ),
            event_indices=[
                event.current_frame
                for event in events
            ]
        )

    pending = []

    for event in result.events:

        if pending:

            consecutive = (
                event.current_frame
                == pending[-1].current_frame + 1
            )

            if not consecutive:

                result.groups.append(
                    create_group(pending)
                )

                pending = []

        pending.append(event)

    if pending:

        result.groups.append(
            create_group(pending)
        )

    result.group_count = len(result.groups)

    return finish()




# ============================================================
# V3.5.1 - Dense optical flow and vector metrics
# ============================================================

@dataclass(frozen=True)
class OpticalFlowConfig:

    pyr_scale: float = 0.5
    levels: int = 3
    winsize: int = 21
    iterations: int = 5
    poly_n: int = 7
    poly_sigma: float = 1.5
    flags: int = 0


@dataclass
class OpticalFlowMetrics:

    width: int = 0
    height: int = 0

    total_pixels: int = 0
    analyzed_pixels: int = 0

    magnitude_min: float = 0.0
    magnitude_max: float = 0.0
    magnitude_mean: float = 0.0
    magnitude_median: float = 0.0
    magnitude_std: float = 0.0

    magnitude_p90: float = 0.0
    magnitude_p95: float = 0.0
    magnitude_p99: float = 0.0

    mean_dx: float = 0.0
    mean_dy: float = 0.0

    median_dx: float = 0.0
    median_dy: float = 0.0

    resultant_magnitude: float = 0.0

    predominant_direction_deg: float | None = None
    vector_coherence: float | None = None

    activity_threshold_px: float = 0.5

    active_pixels: int = 0
    active_percentage: float = 0.0

    active_mean_magnitude: float | None = None
    active_mean_dx: float | None = None
    active_mean_dy: float | None = None

    active_direction_deg: float | None = None
    active_vector_coherence: float | None = None

    delta_seconds: float | None = None

    mean_speed_px_s: float | None = None
    median_speed_px_s: float | None = None
    p95_speed_px_s: float | None = None

    processing_seconds: float = 0.0

    def to_dict(self):
        return asdict(self)


def calculate_dense_optical_flow(
    previous_gray,
    current_gray,
    config: OpticalFlowConfig | None = None
):

    import cv2
    import numpy as np
    import math

    if config is None:
        config = OpticalFlowConfig()

    if not isinstance(previous_gray, np.ndarray):
        raise TypeError("Imagen anterior invalida.")

    if not isinstance(current_gray, np.ndarray):
        raise TypeError("Imagen actual invalida.")

    if previous_gray.ndim != 2 or current_gray.ndim != 2:
        raise ValueError(
            "Se requieren imagenes en escala de grises."
        )

    if previous_gray.shape != current_gray.shape:
        raise ValueError(
            "Las dimensiones de las imagenes no coinciden."
        )

    if (
        previous_gray.dtype != np.uint8
        or current_gray.dtype != np.uint8
    ):
        raise ValueError(
            "Se requieren imagenes uint8."
        )

    if min(previous_gray.shape) < 16:
        raise ValueError(
            "Dimensiones insuficientes para flujo optico."
        )

    # PF02: validate real scalar parameter compatibility.
    for name in ("pyr_scale", "poly_sigma"):

        value = getattr(config, name)

        if (
            not isinstance(
                value,
                (int, float, np.integer, np.floating)
            )
            or isinstance(value, (bool, np.bool_))
        ):
            raise ValueError(
                f"Parametro escalar real requerido: {name}"
            )

    if not (
        math.isfinite(config.pyr_scale)
        and 0 < config.pyr_scale < 1
    ):
        raise ValueError("pyr_scale invalido.")

    for name in (
        "levels",
        "winsize",
        "iterations",
        "poly_n",
        "flags"
    ):

        value = getattr(config, name)

        if type(value) is not int:
            raise ValueError(
                f"Parametro entero requerido: {name}"
            )

        # PF02: OpenCV integer representation boundary.
        if not -(2**31) <= value <= 2**31 - 1:
            raise ValueError(
                f"Parametro fuera del rango int32: {name}"
            )

    if config.levels < 1:
        raise ValueError("levels invalido.")

    if config.winsize < 5 or config.winsize % 2 == 0:
        raise ValueError("winsize invalido.")

    if config.iterations < 1:
        raise ValueError("iterations invalido.")

    if config.poly_n not in (5, 7):
        raise ValueError("poly_n debe ser 5 o 7.")

    if not (
        math.isfinite(config.poly_sigma)
        and config.poly_sigma > 0
    ):
        raise ValueError("poly_sigma invalido.")

    allowed_flags = (
        0,
        cv2.OPTFLOW_FARNEBACK_GAUSSIAN
    )

    if config.flags not in allowed_flags:
        raise ValueError("flags no soportados.")

    previous_gray = np.ascontiguousarray(previous_gray)
    current_gray = np.ascontiguousarray(current_gray)

    # Identical analysis images have zero observable displacement.
    if np.array_equal(previous_gray, current_gray):

        flow = np.zeros(
            (
                previous_gray.shape[0],
                previous_gray.shape[1],
                2
            ),
            dtype=np.float32
        )

    else:

        flow = cv2.calcOpticalFlowFarneback(
            previous_gray,
            current_gray,
            None,
            config.pyr_scale,
            config.levels,
            config.winsize,
            config.iterations,
            config.poly_n,
            config.poly_sigma,
            config.flags
        )

    expected_shape = (
        previous_gray.shape[0],
        previous_gray.shape[1],
        2
    )

    if flow is None or flow.shape != expected_shape:
        raise RuntimeError(
            "Campo vectorial invalido."
        )

    if not np.all(np.isfinite(flow)):
        raise RuntimeError(
            "Campo vectorial con valores no finitos."
        )

    return flow


def calculate_flow_metrics(
    flow,
    activity_threshold_px: float = 0.5,
    delta_seconds: float | None = None,
    analysis_mask=None
) -> OpticalFlowMetrics:

    import numpy as np
    import math
    import time

    start = time.perf_counter()

    if not isinstance(flow, np.ndarray):
        raise TypeError("Campo vectorial invalido.")

    if (
        flow.ndim != 3
        or flow.shape[2] != 2
        or flow.shape[0] == 0
        or flow.shape[1] == 0
    ):
        raise ValueError(
            "El campo vectorial debe ser H x W x 2."
        )

    if not np.issubdtype(flow.dtype, np.floating):
        raise ValueError(
            "El campo vectorial debe ser flotante."
        )

    if not np.all(np.isfinite(flow)):
        raise ValueError(
            "Campo vectorial no finito."
        )

    if not (
        math.isfinite(activity_threshold_px)
        and activity_threshold_px > 0
    ):
        raise ValueError(
            "Umbral de actividad invalido."
        )

    if delta_seconds is not None:

        if not (
            math.isfinite(delta_seconds)
            and delta_seconds > 0
        ):
            raise ValueError(
                "Intervalo temporal invalido."
            )

    height, width = flow.shape[:2]

    if analysis_mask is not None:

        if not isinstance(analysis_mask, np.ndarray):
            raise TypeError("Mascara invalida.")

        if analysis_mask.shape != (height, width):
            raise ValueError(
                "Dimensiones de mascara incorrectas."
            )

        if analysis_mask.dtype != np.bool_:
            raise ValueError(
                "La mascara debe ser booleana."
            )

        vectors = flow[analysis_mask]

    else:

        vectors = flow.reshape(-1, 2)

    if len(vectors) == 0:
        raise ValueError(
            "No existen pixeles para analizar."
        )

    vectors = vectors.astype(
        np.float64,
        copy=False
    )

    dx = vectors[:, 0]
    dy = vectors[:, 1]

    magnitude = np.hypot(dx, dy)

    if not np.all(np.isfinite(magnitude)):
        raise ValueError("Magnitudes no finitas.")

    epsilon = 1e-6

    def direction_and_coherence(x, y, m):

        total_magnitude = float(np.sum(m))

        if total_magnitude <= epsilon:
            return None, None

        sum_x = float(np.sum(x))
        sum_y = float(np.sum(y))

        resultant = math.hypot(
            sum_x,
            sum_y
        )

        coherence = min(
            1.0,
            max(
                0.0,
                resultant / total_magnitude
            )
        )

        if resultant <= epsilon * total_magnitude:
            direction = None

        else:
            direction = (
                math.degrees(
                    math.atan2(sum_y, sum_x)
                ) % 360.0
            )

        return direction, coherence

    direction, coherence = direction_and_coherence(
        dx,
        dy,
        magnitude
    )

    mean_dx = float(np.mean(dx))
    mean_dy = float(np.mean(dy))

    active = magnitude >= activity_threshold_px

    active_count = int(np.count_nonzero(active))

    p90, p95, p99 = np.percentile(
        magnitude,
        [90, 95, 99]
    )

    result = OpticalFlowMetrics(

        width=width,
        height=height,

        total_pixels=width * height,
        analyzed_pixels=len(vectors),

        magnitude_min=float(np.min(magnitude)),
        magnitude_max=float(np.max(magnitude)),
        magnitude_mean=float(np.mean(magnitude)),
        magnitude_median=float(np.median(magnitude)),
        magnitude_std=float(np.std(magnitude)),

        magnitude_p90=float(p90),
        magnitude_p95=float(p95),
        magnitude_p99=float(p99),

        mean_dx=mean_dx,
        mean_dy=mean_dy,

        median_dx=float(np.median(dx)),
        median_dy=float(np.median(dy)),

        resultant_magnitude=math.hypot(
            mean_dx,
            mean_dy
        ),

        predominant_direction_deg=direction,
        vector_coherence=coherence,

        activity_threshold_px=activity_threshold_px,

        active_pixels=active_count,

        active_percentage=(
            100 * active_count / len(vectors)
        ),

        delta_seconds=delta_seconds
    )

    if active_count > 0:

        active_dx = dx[active]
        active_dy = dy[active]
        active_magnitude = magnitude[active]

        result.active_mean_dx = float(
            np.mean(active_dx)
        )

        result.active_mean_dy = float(
            np.mean(active_dy)
        )

        result.active_mean_magnitude = float(
            np.mean(active_magnitude)
        )

        (
            result.active_direction_deg,
            result.active_vector_coherence
        ) = direction_and_coherence(
            active_dx,
            active_dy,
            active_magnitude
        )

    if delta_seconds is not None:

        result.mean_speed_px_s = (
            result.magnitude_mean
            / delta_seconds
        )

        result.median_speed_px_s = (
            result.magnitude_median
            / delta_seconds
        )

        result.p95_speed_px_s = (
            result.magnitude_p95
            / delta_seconds
        )

    result.processing_seconds = round(
        time.perf_counter() - start,
        6
    )

    return result




# ============================================================
# V3.5.2 - Regional optical flow analysis
# ============================================================

@dataclass
class RegionalFlowCell:

    region_id: int

    row: int
    column: int

    x: int
    y: int

    width: int
    height: int

    total_pixels: int
    analyzed_pixels: int

    valid_percentage: float

    valid: bool = False
    active: bool = False

    metrics: OpticalFlowMetrics | None = None

    def to_dict(self):
        return asdict(self)


@dataclass
class RegionalFlowAnalysisResult:

    width: int = 0
    height: int = 0

    grid_rows: int = 3
    grid_columns: int = 3

    total_regions: int = 0
    valid_regions: int = 0
    excluded_regions: int = 0

    active_regions: int = 0
    active_regions_percentage: float = 0.0

    total_pixels: int = 0
    analyzed_pixels: int = 0
    excluded_pixels: int = 0

    activity_threshold_px: float = 0.5
    regional_activity_threshold_pct: float = 10.0

    minimum_valid_percentage: float = 10.0

    global_metrics: OpticalFlowMetrics | None = None

    regional_magnitude_mean: float | None = None
    regional_magnitude_std: float | None = None

    regional_magnitude_min: float | None = None
    regional_magnitude_max: float | None = None

    dominant_region_id: int | None = None
    dominant_region_magnitude: float | None = None

    interregional_direction_coherence: float | None = None

    processing_seconds: float = 0.0

    regions: list[RegionalFlowCell] = field(
        default_factory=list
    )

    warnings: list[str] = field(
        default_factory=list
    )

    def to_dict(self):
        return asdict(self)


def analyze_regional_flow(
    flow,
    grid_rows: int = 3,
    grid_columns: int = 3,
    activity_threshold_px: float = 0.5,
    regional_activity_threshold_pct: float = 10.0,
    minimum_valid_percentage: float = 10.0,
    delta_seconds: float | None = None,
    analysis_mask=None
) -> RegionalFlowAnalysisResult:

    import numpy as np
    import math
    import time

    start = time.perf_counter()

    if not isinstance(flow, np.ndarray):
        raise TypeError("Campo vectorial invalido.")

    if (
        flow.ndim != 3
        or flow.shape[2] != 2
        or flow.shape[0] == 0
        or flow.shape[1] == 0
    ):
        raise ValueError(
            "El campo vectorial debe ser H x W x 2."
        )

    height, width = flow.shape[:2]

    if (
        type(grid_rows) is not int
        or type(grid_columns) is not int
    ):
        raise ValueError(
            "La cuadricula requiere valores enteros."
        )

    if not (
        1 <= grid_rows <= height
        and 1 <= grid_columns <= width
    ):
        raise ValueError(
            "Dimensiones de cuadricula invalidas."
        )

    if grid_rows * grid_columns > 256:
        raise ValueError(
            "Maximo permitido: 256 regiones."
        )

    for name, value in (

        (
            "regional_activity_threshold_pct",
            regional_activity_threshold_pct
        ),

        (
            "minimum_valid_percentage",
            minimum_valid_percentage
        )
    ):

        if not (
            math.isfinite(value)
            and 0 < value <= 100
        ):
            raise ValueError(
                f"Porcentaje invalido: {name}"
            )

    global_metrics = calculate_flow_metrics(
        flow,
        activity_threshold_px=activity_threshold_px,
        delta_seconds=delta_seconds,
        analysis_mask=analysis_mask
    )

    result = RegionalFlowAnalysisResult(

        width=width,
        height=height,

        grid_rows=grid_rows,
        grid_columns=grid_columns,

        total_regions=grid_rows * grid_columns,

        total_pixels=width * height,

        analyzed_pixels=global_metrics.analyzed_pixels,

        excluded_pixels=(
            width * height
            - global_metrics.analyzed_pixels
        ),

        activity_threshold_px=activity_threshold_px,

        regional_activity_threshold_pct=(
            regional_activity_threshold_pct
        ),

        minimum_valid_percentage=(
            minimum_valid_percentage
        ),

        global_metrics=global_metrics
    )

    valid_cells = []
    active_cells = []

    for row in range(grid_rows):

        y0 = row * height // grid_rows
        y1 = (row + 1) * height // grid_rows

        for column in range(grid_columns):

            x0 = column * width // grid_columns
            x1 = (column + 1) * width // grid_columns

            region_id = (
                row * grid_columns
                + column + 1
            )

            regional_flow = flow[
                y0:y1,
                x0:x1
            ]

            region_width = x1 - x0
            region_height = y1 - y0

            total_pixels = (
                region_width * region_height
            )

            if analysis_mask is None:

                regional_mask = None

                analyzed_pixels = total_pixels

            else:

                regional_mask = analysis_mask[
                    y0:y1,
                    x0:x1
                ]

                analyzed_pixels = int(
                    np.count_nonzero(regional_mask)
                )

            valid_percentage = (
                100.0
                * analyzed_pixels
                / total_pixels
            )

            cell = RegionalFlowCell(

                region_id=region_id,

                row=row,
                column=column,

                x=x0,
                y=y0,

                width=region_width,
                height=region_height,

                total_pixels=total_pixels,
                analyzed_pixels=analyzed_pixels,

                valid_percentage=valid_percentage
            )

            if (
                analyzed_pixels > 0
                and valid_percentage
                >= minimum_valid_percentage
            ):

                cell.metrics = calculate_flow_metrics(

                    regional_flow,

                    activity_threshold_px=(
                        activity_threshold_px
                    ),

                    delta_seconds=delta_seconds,

                    analysis_mask=regional_mask
                )

                cell.valid = True

                cell.active = (
                    cell.metrics.active_percentage
                    >= regional_activity_threshold_pct
                )

                valid_cells.append(cell)

                if cell.active:
                    active_cells.append(cell)

            result.regions.append(cell)

    result.valid_regions = len(valid_cells)

    result.excluded_regions = (
        result.total_regions
        - result.valid_regions
    )

    result.active_regions = len(active_cells)

    if result.valid_regions > 0:

        result.active_regions_percentage = (
            100.0
            * result.active_regions
            / result.valid_regions
        )

        magnitudes = np.array(

            [
                cell.metrics.magnitude_mean
                for cell in valid_cells
            ],

            dtype=np.float64
        )

        result.regional_magnitude_mean = float(
            np.mean(magnitudes)
        )

        result.regional_magnitude_std = float(
            np.std(magnitudes)
        )

        result.regional_magnitude_min = float(
            np.min(magnitudes)
        )

        result.regional_magnitude_max = float(
            np.max(magnitudes)
        )

    else:

        result.warnings.append(
            "No existen regiones con cobertura suficiente."
        )

    if active_cells:

        dominant = max(

            active_cells,

            key=lambda cell:
                cell.metrics.magnitude_mean
        )

        result.dominant_region_id = (
            dominant.region_id
        )

        result.dominant_region_magnitude = (
            dominant.metrics.magnitude_mean
        )

        sum_x = 0.0
        sum_y = 0.0
        sum_magnitude = 0.0

        for cell in active_cells:

            metrics = cell.metrics

            dx = metrics.active_mean_dx
            dy = metrics.active_mean_dy

            if dx is None or dy is None:
                continue

            magnitude = math.hypot(dx, dy)

            if magnitude <= 1e-6:
                continue

            sum_x += dx / magnitude
            sum_y += dy / magnitude

            sum_magnitude += 1.0

        if sum_magnitude > 0:

            result.interregional_direction_coherence = (
                min(
                    1.0,
                    math.hypot(sum_x, sum_y)
                    / sum_magnitude
                )
            )

    result.processing_seconds = round(
        time.perf_counter() - start,
        6
    )

    return result




# ============================================================
# V3.5.3 - Sequential video motion analysis
# ============================================================

@dataclass
class VideoMotionTransition:

    previous_frame: int
    current_frame: int

    timestamp_seconds: float | None = None
    delta_seconds: float | None = None

    temporal_gap: bool | None = None

    optical_flow_seconds: float = 0.0
    regional_analysis_seconds: float = 0.0

    regional_analysis: RegionalFlowAnalysisResult | None = None

    def to_dict(self):
        return asdict(self)


@dataclass
class VideoMotionAnalysisResult:

    filename: str

    total_frames: int = 0
    comparisons: int = 0

    expected_frames: int | None = None
    frame_count_matches: bool | None = None

    source_width: int = 0
    source_height: int = 0

    analysis_width: int = 0
    analysis_height: int = 0

    roi: tuple[int, int, int, int] | None = None

    grid_rows: int = 3
    grid_columns: int = 3

    activity_threshold_px: float = 0.5

    regional_activity_threshold_pct: float = 10.0
    minimum_valid_percentage: float = 10.0

    optical_flow_config: OpticalFlowConfig | None = None

    decode_completed: bool = False
    timing_available: bool = False

    temporal_gap_count: int | None = None

    magnitude_mean: float | None = None
    magnitude_median: float | None = None
    magnitude_std: float | None = None
    magnitude_max: float | None = None

    magnitude_max_frame: int | None = None

    active_percentage_mean: float | None = None
    active_regions_mean: float | None = None

    optical_flow_seconds: float = 0.0
    regional_analysis_seconds: float = 0.0

    processing_seconds: float = 0.0

    transitions: list[VideoMotionTransition] = field(
        default_factory=list
    )

    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def to_dict(self):
        return asdict(self)


def analyze_video_motion(
    path,
    expected_frames: int | None = None,
    timing: VideoTimingResult | None = None,
    roi: tuple[int, int, int, int] | None = None,
    grid_rows: int = 3,
    grid_columns: int = 3,
    activity_threshold_px: float = 0.5,
    regional_activity_threshold_pct: float = 10.0,
    minimum_valid_percentage: float = 10.0,
    analysis_mask=None,
    config: OpticalFlowConfig | None = None
) -> VideoMotionAnalysisResult:

    import cv2
    import numpy as np
    import math
    import time

    from pathlib import Path

    start = time.perf_counter()

    video_path = Path(path)

    if not video_path.is_file():
        raise FileNotFoundError(str(video_path))

    if video_path.suffix.lower() not in (".avi", ".mp4"):
        raise ValueError("Solo se admiten videos AVI y MP4.")

    if expected_frames is not None:

        if (
            type(expected_frames) is not int
            or expected_frames < 2
        ):
            raise ValueError(
                "Cantidad esperada de fotogramas invalida."
            )

    if roi is not None:

        if (
            not isinstance(roi, (tuple, list))
            or len(roi) != 4
            or any(type(v) is not int for v in roi)
        ):
            raise ValueError("ROI invalido.")

        x, y, w, h = roi

        if x < 0 or y < 0 or w < 16 or h < 16:
            raise ValueError("Dimensiones ROI invalidas.")

        roi = tuple(roi)

    if config is None:
        config = OpticalFlowConfig()

    if not isinstance(config, OpticalFlowConfig):
        raise TypeError("Configuracion Farneback invalida.")

    result = VideoMotionAnalysisResult(

        filename=video_path.name,

        expected_frames=expected_frames,

        roi=roi,

        grid_rows=grid_rows,
        grid_columns=grid_columns,

        activity_threshold_px=activity_threshold_px,

        regional_activity_threshold_pct=(
            regional_activity_threshold_pct
        ),

        minimum_valid_percentage=(
            minimum_valid_percentage
        ),

        optical_flow_config=config
    )

    timestamps = None
    timing_deltas = None
    gaps = set()

    # Validacion temporal previa al procesamiento.

    if timing is not None:

        values = timing.timestamps_seconds

        valid_timing = (

            timing.filename == video_path.name

            and len(values) >= 2

            and timing.total_frames == len(values)

            and (
                expected_frames is None
                or len(values) == expected_frames
            )

            and timing.repeated_timestamps == 0

            and timing.backward_timestamps == 0

            and all(
                value is not None
                and math.isfinite(value)
                for value in values
            )

            and all(
                values[i] > values[i - 1]
                for i in range(1, len(values))
            )
        )

        if valid_timing:
            try:
                timing_deltas = _resolve_timing_deltas(timing)
            except (ValueError, TypeError, OverflowError):
                valid_timing = False
        if valid_timing:

            timestamps = list(values)

            gaps = set(timing.temporal_gaps)

            if any(
                type(i) is not int
                or not 1 <= i < len(timestamps)
                for i in gaps
            ):

                timestamps = None
                gaps.clear()

                result.warnings.append(
                    "Indices de saltos temporales invalidos."
                )

        else:

            result.warnings.append(
                "Informacion temporal incompatible."
            )

    if timestamps is None:

        result.warnings.append(
            "Sin timestamps verificados. "
            "Velocidades temporales no calculadas."
        )

    capture = cv2.VideoCapture(str(video_path))

    previous_gray = None

    try:

        if not capture.isOpened():
            raise RuntimeError("No se pudo abrir el video.")

        while True:

            success, frame = capture.read()

            if not success:

                result.decode_completed = True

                break

            if (
                frame is None
                or frame.size == 0
                or frame.dtype != np.uint8
            ):
                raise ValueError("Fotograma invalido.")

            height, width = frame.shape[:2]

            if result.total_frames == 0:

                result.source_width = width
                result.source_height = height

            elif (
                width != result.source_width
                or height != result.source_height
            ):
                raise ValueError(
                    "Cambio de dimensiones durante el video."
                )

            if roi is not None:

                x, y, w, h = roi

                if x + w > width or y + h > height:
                    raise ValueError("ROI fuera de la imagen.")

                frame = frame[y:y+h, x:x+w]

            if frame.ndim == 2:

                gray = frame

            elif frame.ndim == 3 and frame.shape[2] == 3:

                gray = cv2.cvtColor(
                    frame,
                    cv2.COLOR_BGR2GRAY
                )

            elif frame.ndim == 3 and frame.shape[2] == 4:

                gray = cv2.cvtColor(
                    frame,
                    cv2.COLOR_BGRA2GRAY
                )

            else:

                raise ValueError(
                    "Formato de fotograma no soportado."
                )

            gray = np.ascontiguousarray(gray)

            if min(gray.shape) < 16:

                raise ValueError(
                    "Imagen demasiado pequena para Farneback."
                )

            if result.total_frames == 0:

                result.analysis_height = gray.shape[0]
                result.analysis_width = gray.shape[1]

            current_index = result.total_frames

            result.total_frames += 1

            if previous_gray is not None:

                timestamp = None
                delta = None
                temporal_gap = None

                if (
                    timestamps is not None
                    and current_index < len(timestamps)
                ):

                    timestamp = timestamps[current_index]

                    delta = timing_deltas[
                        current_index - 1
                    ]

                    temporal_gap = current_index in gaps

                flow_start = time.perf_counter()

                flow = calculate_dense_optical_flow(
                    previous_gray,
                    gray,
                    config=config
                )

                flow_seconds = (
                    time.perf_counter() - flow_start
                )

                regional_start = time.perf_counter()

                regional = analyze_regional_flow(

                    flow,

                    grid_rows=grid_rows,
                    grid_columns=grid_columns,

                    activity_threshold_px=(
                        activity_threshold_px
                    ),

                    regional_activity_threshold_pct=(
                        regional_activity_threshold_pct
                    ),

                    minimum_valid_percentage=(
                        minimum_valid_percentage
                    ),

                    delta_seconds=delta,

                    analysis_mask=analysis_mask
                )

                regional_seconds = (
                    time.perf_counter() - regional_start
                )

                transition = VideoMotionTransition(

                    previous_frame=current_index - 1,
                    current_frame=current_index,

                    timestamp_seconds=timestamp,
                    delta_seconds=delta,

                    temporal_gap=temporal_gap,

                    optical_flow_seconds=flow_seconds,

                    regional_analysis_seconds=(
                        regional_seconds
                    ),

                    regional_analysis=regional
                )

                result.transitions.append(transition)

                result.optical_flow_seconds += flow_seconds

                result.regional_analysis_seconds += (
                    regional_seconds
                )

                del flow

            previous_gray = gray.copy()

    except Exception as exc:

        result.decode_completed = False

        result.errors.append(
            f"{type(exc).__name__}: {exc}"
        )

    finally:

        capture.release()

    result.comparisons = len(result.transitions)

    if result.total_frames < 2:

        result.decode_completed = False

        result.errors.append(
            "Se requieren al menos dos fotogramas."
        )

    if expected_frames is not None:

        result.frame_count_matches = (
            result.total_frames == expected_frames
        )

        if not result.frame_count_matches:

            result.decode_completed = False

            result.errors.append(
                "Cantidad de fotogramas diferente "
                "a la esperada."
            )

    if result.comparisons != max(
        0,
        result.total_frames - 1
    ):

        result.decode_completed = False

        result.errors.append(
            "Perfil temporal de movimiento incompleto."
        )

    # Confirmar correspondencia temporal definitiva.

    result.timing_available = (

        timestamps is not None

        and len(timestamps) == result.total_frames

        and result.decode_completed
    )

    if result.timing_available:

        result.temporal_gap_count = sum(
            t.temporal_gap is True
            for t in result.transitions
        )

    else:

        if timestamps is not None:

            result.warnings.append(
                "Asociacion temporal descartada "
                "por decodificacion incompleta "
                "o cantidad de fotogramas incompatible."
            )

        # Evitar conservar velocidades asociadas
        # a timestamps cuya correspondencia no se confirmo.

        for transition in result.transitions:

            transition.timestamp_seconds = None
            transition.delta_seconds = None
            transition.temporal_gap = None

            regional = transition.regional_analysis

            metrics_list = [regional.global_metrics]

            metrics_list.extend(
                cell.metrics
                for cell in regional.regions
                if cell.metrics is not None
            )

            for metrics in metrics_list:

                metrics.delta_seconds = None
                metrics.mean_speed_px_s = None
                metrics.median_speed_px_s = None
                metrics.p95_speed_px_s = None

    if result.transitions:

        magnitudes = np.array(

            [
                t.regional_analysis.global_metrics.magnitude_mean
                for t in result.transitions
            ],

            dtype=np.float64
        )

        result.magnitude_mean = float(np.mean(magnitudes))

        result.magnitude_median = float(
            np.median(magnitudes)
        )

        result.magnitude_std = float(np.std(magnitudes))

        result.magnitude_max = float(np.max(magnitudes))

        peak = int(np.argmax(magnitudes))

        result.magnitude_max_frame = (
            result.transitions[peak].current_frame
        )

        result.active_percentage_mean = float(

            np.mean([

                t.regional_analysis.global_metrics.active_percentage

                for t in result.transitions
            ])
        )

        result.active_regions_mean = float(

            np.mean([

                t.regional_analysis.active_regions

                for t in result.transitions
            ])
        )

    result.processing_seconds = round(
        time.perf_counter() - start,
        6
    )

    return result




# ============================================================
# V3.5.4a - INTEGRACION MULTIDIMENSIONAL
# ============================================================


@dataclass
class IntegratedVideoTransition:

    previous_frame: int
    current_frame: int

    timestamp_seconds: float
    delta_seconds: float
    temporal_gap: bool

    exact_duplicate: bool
    zero_visual_difference: bool

    mae: float
    mae_excess: float
    robust_z: float | None

    visual_candidate: bool
    visual_severity: str | None

    magnitude_mean: float
    magnitude_median: float
    magnitude_p95: float

    mean_dx: float
    mean_dy: float

    predominant_direction_deg: float | None
    vector_coherence: float | None
    active_vector_coherence: float | None

    active_percentage: float

    active_regions: int
    valid_regions: int
    total_regions: int

    dominant_region_id: int | None
    interregional_direction_coherence: float | None

    mean_speed_px_s: float
    median_speed_px_s: float
    p95_speed_px_s: float

    regional_analysis: RegionalFlowAnalysisResult

    def to_dict(self):
        return asdict(self)


@dataclass
class IntegratedVideoAnalysisResult:

    filename: str

    total_frames: int = 0
    comparisons: int = 0

    source_width: int = 0
    source_height: int = 0

    analysis_width: int = 0
    analysis_height: int = 0

    roi: tuple[int, int, int, int] | None = None

    grid_rows: int = 0
    grid_columns: int = 0

    timing_mode: str | None = None
    effective_fps: float | None = None

    statistical_method: str | None = None

    mae_median: float | None = None
    mae_mad: float | None = None

    exact_duplicate_count: int = 0
    zero_visual_difference_count: int = 0
    visual_candidate_count: int = 0
    temporal_gap_count: int = 0

    duplicate_visual_overlap_count: int = 0
    visual_temporal_overlap_count: int = 0

    integration_completed: bool = False
    processing_seconds: float = 0.0

    transitions: list[IntegratedVideoTransition] = field(
        default_factory=list
    )

    warnings: list[str] = field(
        default_factory=list
    )

    errors: list[str] = field(
        default_factory=list
    )

    def to_dict(self):
        return asdict(self)


def integrate_video_analysis(
    timing: VideoTimingResult,
    duplicates: ExactDuplicateAnalysisResult,
    visual: VisualDifferenceAnalysisResult,
    discontinuities: VisualDiscontinuityAnalysisResult,
    motion: VideoMotionAnalysisResult
) -> IntegratedVideoAnalysisResult:

    import math
    import time
    import copy
    import numpy as np

    start = time.perf_counter()

    expected_types = (
        (timing, VideoTimingResult),
        (duplicates, ExactDuplicateAnalysisResult),
        (visual, VisualDifferenceAnalysisResult),
        (
            discontinuities,
            VisualDiscontinuityAnalysisResult
        ),
        (motion, VideoMotionAnalysisResult)
    )

    for value, expected_type in expected_types:

        if not isinstance(value, expected_type):
            raise TypeError(
                f"Se esperaba {expected_type.__name__}."
            )

    result = IntegratedVideoAnalysisResult(
        filename=timing.filename
    )

    def require(condition, message):

        if not condition:
            raise ValueError(message)

    def finite(value):

        return (
            value is not None
            and math.isfinite(value)
        )

    def close(a, b):

        return (
            finite(a)
            and finite(b)
            and math.isclose(
                a, b,
                rel_tol=1e-8,
                abs_tol=1e-9
            )
        )

    def valid_indices(values, count):

        return (
            all(
                type(i) is int
                and 1 <= i < count
                for i in values
            )
            and len(values) == len(set(values))
        )

    def valid_coherence(value):

        return (
            value is None
            or (
                finite(value)
                and 0 <= value <= 1
            )
        )

    def valid_direction(value):

        return (
            value is None
            or (
                finite(value)
                and 0 <= value < 360
            )
        )

    def validate_metrics(metrics, delta):

        require(
            metrics is not None,
            "I15: Metricas de flujo ausentes."
        )

        magnitudes = [
            metrics.magnitude_min,
            metrics.magnitude_mean,
            metrics.magnitude_median,
            metrics.magnitude_p95,
            metrics.magnitude_max
        ]

        require(
            all(
                finite(v) and v >= 0
                for v in magnitudes
            ),
            "I15: Magnitudes invalidas."
        )

        require(
            metrics.magnitude_min
            <= metrics.magnitude_mean
            <= metrics.magnitude_max,
            "I15: Magnitud media fuera de rango."
        )

        require(
            metrics.magnitude_min
            <= metrics.magnitude_median
            <= metrics.magnitude_p95
            <= metrics.magnitude_max,
            "I15: Percentiles inconsistentes."
        )

        require(
            finite(metrics.mean_dx)
            and finite(metrics.mean_dy),
            "I15: Componentes vectoriales invalidas."
        )

        require(
            valid_direction(
                metrics.predominant_direction_deg
            ),
            "I15: Direccion vectorial invalida."
        )

        require(
            valid_coherence(
                metrics.vector_coherence
            )
            and valid_coherence(
                metrics.active_vector_coherence
            ),
            "I15: Coherencia invalida."
        )

        require(
            metrics.analyzed_pixels > 0
            and 0 <= metrics.active_pixels
            <= metrics.analyzed_pixels,
            "I15: Conteo de pixeles activos invalido."
        )

        require(
            close(
                metrics.active_percentage,
                100.0 * metrics.active_pixels
                / metrics.analyzed_pixels
            ),
            "I15: Porcentaje de actividad inconsistente."
        )

        require(
            close(metrics.delta_seconds, delta),
            "I11: Delta de metricas incompatible."
        )

        speed_pairs = (
            (
                metrics.mean_speed_px_s,
                metrics.magnitude_mean
            ),
            (
                metrics.median_speed_px_s,
                metrics.magnitude_median
            ),
            (
                metrics.p95_speed_px_s,
                metrics.magnitude_p95
            )
        )

        for speed, magnitude in speed_pairs:

            require(
                close(speed, magnitude / delta),
                "I15: Velocidad inconsistente."
            )

    try:

        # ----------------------------------------------------
        # I01 - IDENTIDAD NOMINAL
        # ----------------------------------------------------

        analyses = (
            duplicates,
            visual,
            discontinuities,
            motion
        )

        require(
            bool(timing.filename)
            and all(
                a.filename == timing.filename
                for a in analyses
            ),
            "I01: Nombres de archivo incompatibles."
        )

        # ----------------------------------------------------
        # I02 / I03 - FOTOGRAMAS Y TRANSICIONES
        # ----------------------------------------------------

        count = timing.total_frames

        require(
            type(count) is int and count >= 2,
            "I02: Conteo temporal insuficiente."
        )

        require(
            all(
                a.total_frames == count
                for a in analyses
            ),
            "I02: Conteos de fotogramas incompatibles."
        )

        comparisons = count - 1

        require(
            all(
                a.comparisons == comparisons
                for a in analyses
            ),
            "I03: Conteos de transiciones incompatibles."
        )

        require(
            len(visual.mae_values) == comparisons
            and len(motion.transitions) == comparisons,
            "I03: Longitud de perfiles incompatible."
        )

        # ----------------------------------------------------
        # I04 - SECUENCIA DE INDICES
        # ----------------------------------------------------

        expected_indices = list(range(1, count))

        require(
            list(visual.frame_indices)
            == expected_indices,
            "I04: Indices MAE incompatibles."
        )

        require(
            all(
                t.previous_frame == i
                and t.current_frame == i + 1
                for i, t in enumerate(
                    motion.transitions
                )
            ),
            "I04: Indices de movimiento incompatibles."
        )

        # ----------------------------------------------------
        # I05 / I06 - ESTADO DE ANALISIS
        # ----------------------------------------------------

        require(
            all(
                a.decode_completed
                for a in (
                    duplicates,
                    visual,
                    motion
                )
            ),
            "I05: Decodificacion incompleta."
        )

        require(
            all(
                a.frame_count_matches is not False
                for a in (
                    timing,
                    duplicates,
                    visual,
                    motion
                )
            ),
            "I05: Discrepancia de fotogramas."
        )

        require(
            all(
                not a.errors
                for a in analyses
            ),
            "I06: Existen errores previos."
        )

        # ----------------------------------------------------
        # I07 / I08 - GEOMETRIA Y ROI
        # ----------------------------------------------------

        require(
            visual.source_width == motion.source_width
            and visual.source_height == motion.source_height
            and visual.source_width > 0
            and visual.source_height > 0,
            "I07: Dimensiones originales incompatibles."
        )

        require(
            visual.analysis_width == motion.analysis_width
            and visual.analysis_height == motion.analysis_height
            and visual.analysis_width > 0
            and visual.analysis_height > 0,
            "I08: Dimensiones de analisis incompatibles."
        )

        def normalize_roi(value):

            return (
                tuple(value)
                if value is not None
                else None
            )

        roi = normalize_roi(visual.roi)

        require(
            roi == normalize_roi(motion.roi)
            and roi == normalize_roi(discontinuities.roi),
            "I08: ROI incompatibles."
        )

        width = visual.analysis_width
        height = visual.analysis_height

        if roi is None:

            require(
                width == visual.source_width
                and height == visual.source_height,
                "I08: Geometria completa inconsistente."
            )

        else:

            require(
                len(roi) == 4
                and all(type(v) is int for v in roi),
                "I08: ROI invalido."
            )

            x, y, w, h = roi

            require(
                x >= 0 and y >= 0
                and w == width
                and h == height
                and x + w <= visual.source_width
                and y + h <= visual.source_height,
                "I08: ROI fuera de limites."
            )

        pixels = width * height

        # ----------------------------------------------------
        # I10 / I11 / I12 - REFERENCIA TEMPORAL
        # ----------------------------------------------------

        timestamps = list(
            timing.timestamps_seconds
        )

        require(
            len(timestamps) == count
            and timing.valid_timestamps == count
            and timing.missing_timestamps == 0
            and timing.repeated_timestamps == 0
            and timing.backward_timestamps == 0
            and all(finite(t) for t in timestamps),
            "I10: Timestamps invalidos."
        )

        require(
            all(
                timestamps[i] > timestamps[i - 1]
                for i in expected_indices
            ),
            "I10: Timestamps no crecientes."
        )

        require(
            all(
                a.timing_available
                for a in analyses
            ),
            "I10: Informacion temporal incompleta."
        )

        require(
            len(visual.timestamps_seconds)
            == comparisons,
            "I10: Perfil temporal MAE incompleto."
        )

        try:
            timing_deltas = _resolve_timing_deltas(timing)
        except (ValueError, TypeError, OverflowError) as exc:
            raise ValueError(
                f"I10: Referencia temporal incompatible: {exc}"
            ) from exc

        require(
            valid_indices(
                timing.temporal_gaps,
                count
            ),
            "I12: Indices de saltos invalidos."
        )

        gap_indices = set(
            timing.temporal_gaps
        )

        require(
            valid_indices(
                discontinuities.temporal_gap_indices,
                count
            )
            and set(
                discontinuities.temporal_gap_indices
            ) == gap_indices,
            "I12: Saltos visuales incompatibles."
        )

        require(
            motion.temporal_gap_count
            == len(gap_indices),
            "I12: Conteo de saltos incompatible."
        )

        # ----------------------------------------------------
        # I13 - REDUNDANCIA EXACTA
        # ----------------------------------------------------

        require(
            valid_indices(
                duplicates.duplicate_indices,
                count
            ),
            "I13: Indices redundantes invalidos."
        )

        duplicate_indices = set(
            duplicates.duplicate_indices
        )

        require(
            duplicates.redundant_frames
            == len(duplicate_indices),
            "I13: Conteo redundante incompatible."
        )

        mae_values = [
            float(v)
            for v in visual.mae_values
        ]

        require(
            all(
                finite(v) and 0 <= v <= 255
                for v in mae_values
            ),
            "I15: Valores MAE invalidos."
        )

        zero_indices = {
            i
            for i, value in enumerate(
                mae_values, 1
            )
            if value == 0
        }

        require(
            len(zero_indices)
            == visual.zero_difference_pairs,
            "I13: Conteo MAE cero incompatible."
        )

        require(
            duplicate_indices.issubset(
                zero_indices
            ),
            "I13: Redundancia exacta con MAE no nulo."
        )

        # ----------------------------------------------------
        # I14 - DISCONTINUIDADES VISUALES
        # ----------------------------------------------------

        median = float(np.median(mae_values))

        mad = float(
            np.median(
                np.abs(
                    np.asarray(mae_values) - median
                )
            )
        )

        require(
            close(median, visual.mae_median)
            and close(mad, visual.mae_mad)
            and close(
                median,
                discontinuities.mae_median
            )
            and close(
                mad,
                discontinuities.mae_mad
            ),
            "I14: Estadisticas MAE incompatibles."
        )

        expected_method = (
            "ROBUST_Z"
            if mad > 0
            else "ZERO_MAD_FALLBACK"
        )

        require(
            discontinuities.statistical_method
            == expected_method,
            "I14: Metodo estadistico incompatible."
        )

        moderate = discontinuities.moderate_threshold
        high = discontinuities.high_threshold
        very_high = discontinuities.very_high_threshold
        floor = discontinuities.minimum_mae_excess

        require(
            all(
                finite(v)
                for v in (
                    moderate,
                    high,
                    very_high,
                    floor
                )
            )
            and 0 < moderate < high < very_high
            and 0 <= floor <= 255,
            "I14: Umbrales estadisticos invalidos."
        )

        events = {}

        for event in discontinuities.events:

            i = event.current_frame

            require(
                type(i) is int
                and 1 <= i < count
                and i not in events
                and event.previous_frame == i - 1,
                "I14: Indice de evento invalido."
            )

            events[i] = event

        require(
            len(events)
            == discontinuities.candidate_count,
            "I14: Conteo de eventos incompatible."
        )

        severity_counts = {
            "MODERATE": 0,
            "HIGH": 0,
            "VERY_HIGH": 0,
            "UNCLASSIFIED": 0
        }

        integrated = []

        # ----------------------------------------------------
        # INTEGRACION POR TRANSICION
        # ----------------------------------------------------

        for i in expected_indices:

            index = i - 1

            transition = motion.transitions[index]

            timestamp = timestamps[i]

            delta = timing_deltas[index]

            gap = i in gap_indices

            require(
                finite(delta) and delta > 0,
                f"I11: Delta invalido en F{i}."
            )

            require(
                close(
                    visual.timestamps_seconds[index],
                    timestamp
                )
                and close(
                    transition.timestamp_seconds,
                    timestamp
                ),
                f"I10: Timestamp incompatible en F{i}."
            )

            require(
                close(
                    transition.delta_seconds,
                    delta
                ),
                f"I11: Delta incompatible en F{i}."
            )

            require(
                transition.temporal_gap is gap,
                f"I12: Salto incompatible en F{i}."
            )

            regional = transition.regional_analysis

            require(
                regional is not None,
                f"I09: Analisis regional ausente en F{i}."
            )

            metrics = regional.global_metrics

            require(
                metrics is not None,
                f"I09: Flujo global ausente en F{i}."
            )

            # I09 - MISMA AREA ESPACIAL

            require(
                regional.width == width
                and regional.height == height
                and regional.total_pixels == pixels
                and regional.analyzed_pixels == pixels
                and regional.excluded_pixels == 0
                and metrics.width == width
                and metrics.height == height
                and metrics.total_pixels == pixels
                and metrics.analyzed_pixels == pixels,
                f"I09: Area o mascara incompatible en F{i}."
            )

            require(
                regional.grid_rows == motion.grid_rows
                and regional.grid_columns == motion.grid_columns
                and regional.grid_rows > 0
                and regional.grid_columns > 0,
                f"I09: Rejilla incompatible en F{i}."
            )

            region_count = (
                regional.grid_rows
                * regional.grid_columns
            )

            require(
                regional.total_regions == region_count
                and regional.valid_regions == region_count
                and regional.excluded_regions == 0
                and len(regional.regions) == region_count,
                f"I09: Regiones incompatibles en F{i}."
            )

            require(
                sum(
                    c.total_pixels
                    for c in regional.regions
                ) == pixels,
                f"I09: Cobertura regional invalida en F{i}."
            )

            require(
                [
                    c.region_id
                    for c in regional.regions
                ] == list(range(1, region_count + 1)),
                f"I09: Identificadores regionales invalidos en F{i}."
            )

            require(
                regional.active_regions
                == sum(
                    c.active
                    for c in regional.regions
                ),
                f"I15: Actividad regional inconsistente en F{i}."
            )

            require(
                valid_coherence(
                    regional.interregional_direction_coherence
                ),
                f"I15: Coherencia regional invalida en F{i}."
            )

            active_ids = {
                c.region_id
                for c in regional.regions
                if c.active
            }

            require(
                (
                    regional.dominant_region_id in active_ids
                    if active_ids
                    else regional.dominant_region_id is None
                ),
                f"I15: Region dominante invalida en F{i}."
            )

            validate_metrics(metrics, delta)

            for cell in regional.regions:

                require(
                    cell.valid
                    and cell.metrics is not None
                    and cell.analyzed_pixels
                    == cell.total_pixels
                    and cell.metrics.analyzed_pixels
                    == cell.total_pixels,
                    f"I09: Cobertura regional incompatible en F{i}."
                )

                validate_metrics(
                    cell.metrics,
                    delta
                )

            # I14 - RECONSTRUCCION ESTADISTICA

            mae = mae_values[index]

            excess = mae - median

            robust_z = (
                0.6745 * excess / mad
                if mad > 0
                else None
            )

            require(
                robust_z is None
                or finite(robust_z),
                f"I15: Z robusto invalido en F{i}."
            )

            candidate = (
                excess > 0
                and excess >= floor
                and (
                    robust_z is None
                    or robust_z > moderate
                )
            )

            severity = None

            if candidate:

                if robust_z is None:
                    severity = "UNCLASSIFIED"

                elif robust_z > very_high:
                    severity = "VERY_HIGH"

                elif robust_z > high:
                    severity = "HIGH"

                else:
                    severity = "MODERATE"

                severity_counts[severity] += 1

            event = events.get(i)

            require(
                candidate == (event is not None),
                f"I14: Candidato incompatible en F{i}."
            )

            if event is not None:

                require(
                    close(event.mae, mae)
                    and close(event.mae_excess, excess)
                    and event.severity == severity,
                    f"I14: Evento incompatible en F{i}."
                )

                require(
                    (
                        event.robust_z is None
                        if robust_z is None
                        else close(
                            event.robust_z,
                            robust_z
                        )
                    ),
                    f"I14: Z robusto incompatible en F{i}."
                )

                require(
                    close(
                        event.timestamp_seconds,
                        timestamp
                    )
                    and close(
                        event.delta_ms,
                        delta * 1000
                    )
                    and event.temporal_gap is gap,
                    f"I14: Tiempo de evento incompatible en F{i}."
                )

            # REGISTRO MULTIDIMENSIONAL

            integrated.append(
                IntegratedVideoTransition(

                    previous_frame=i - 1,
                    current_frame=i,

                    timestamp_seconds=timestamp,
                    delta_seconds=delta,
                    temporal_gap=gap,

                    exact_duplicate=(
                        i in duplicate_indices
                    ),

                    zero_visual_difference=(
                        i in zero_indices
                    ),

                    mae=mae,
                    mae_excess=excess,
                    robust_z=robust_z,

                    visual_candidate=candidate,
                    visual_severity=severity,

                    magnitude_mean=(
                        metrics.magnitude_mean
                    ),

                    magnitude_median=(
                        metrics.magnitude_median
                    ),

                    magnitude_p95=(
                        metrics.magnitude_p95
                    ),

                    mean_dx=metrics.mean_dx,
                    mean_dy=metrics.mean_dy,

                    predominant_direction_deg=(
                        metrics.predominant_direction_deg
                    ),

                    vector_coherence=(
                        metrics.vector_coherence
                    ),

                    active_vector_coherence=(
                        metrics.active_vector_coherence
                    ),

                    active_percentage=(
                        metrics.active_percentage
                    ),

                    active_regions=(
                        regional.active_regions
                    ),

                    valid_regions=(
                        regional.valid_regions
                    ),

                    total_regions=(
                        regional.total_regions
                    ),

                    dominant_region_id=(
                        regional.dominant_region_id
                    ),

                    interregional_direction_coherence=(
                        regional.interregional_direction_coherence
                    ),

                    mean_speed_px_s=(
                        metrics.mean_speed_px_s
                    ),

                    median_speed_px_s=(
                        metrics.median_speed_px_s
                    ),

                    p95_speed_px_s=(
                        metrics.p95_speed_px_s
                    ),

                    regional_analysis=copy.deepcopy(
                        regional
                    )
                )
            )

        # ----------------------------------------------------
        # VALIDACION DE RESUMENES
        # ----------------------------------------------------

        require(
            severity_counts["MODERATE"]
            == discontinuities.moderate_count
            and severity_counts["HIGH"]
            == discontinuities.high_count
            and severity_counts["VERY_HIGH"]
            == discontinuities.very_high_count
            and severity_counts["UNCLASSIFIED"]
            == discontinuities.unclassified_count,
            "I14: Conteos de severidad incompatibles."
        )

        visual_indices = set(events)

        require(
            len(visual_indices & gap_indices)
            == discontinuities.visual_temporal_overlap_count,
            "I14: Coincidencias visual-temporal incompatibles."
        )

        # ----------------------------------------------------
        # RESULTADO CONSOLIDADO
        # ----------------------------------------------------

        result.total_frames = count
        result.comparisons = comparisons

        result.source_width = visual.source_width
        result.source_height = visual.source_height

        result.analysis_width = width
        result.analysis_height = height

        result.roi = roi

        result.grid_rows = motion.grid_rows
        result.grid_columns = motion.grid_columns

        result.timing_mode = timing.timing_mode
        result.effective_fps = timing.effective_fps

        result.statistical_method = expected_method

        result.mae_median = median
        result.mae_mad = mad

        result.exact_duplicate_count = len(
            duplicate_indices
        )

        result.zero_visual_difference_count = len(
            zero_indices
        )

        result.visual_candidate_count = len(
            visual_indices
        )

        result.temporal_gap_count = len(
            gap_indices
        )

        result.duplicate_visual_overlap_count = len(
            duplicate_indices & zero_indices
        )

        result.visual_temporal_overlap_count = len(
            visual_indices & gap_indices
        )

        for label, analysis in (
            ("V3.1", timing),
            ("V3.2", duplicates),
            ("V3.3", visual),
            ("V3.4", discontinuities),
            ("V3.5.3", motion)
        ):

            result.warnings.extend(
                f"{label}: {warning}"
                for warning in analysis.warnings
            )

        result.warnings.append(
            "Identidad nominal verificada; "
            "SHA256 comun no disponible."
        )

        result.transitions = integrated

        result.integration_completed = True

    except Exception as exc:

        result.integration_completed = False

        result.transitions.clear()

        result.errors.append(
            f"{type(exc).__name__}: {exc}"
        )

    finally:

        result.processing_seconds = round(
            time.perf_counter() - start,
            6
        )

    return result


# ============================================================
# FIN V3.5.4a
# ============================================================




# ============================================================
# V3.5.4b.1 - Statistical correlation foundations
# ============================================================

from dataclasses import dataclass, asdict
import math
import numpy as np


@dataclass
class CorrelationPairResult:
    """Descriptive correlation between two aligned series."""

    variable_x: str
    variable_y: str

    total_pairs: int = 0
    valid_pairs: int = 0
    excluded_pairs: int = 0

    valid_percentage: float = 0.0

    minimum_pairs: int = 3

    pearson: float | None = None
    spearman: float | None = None

    constant_x: bool = False
    constant_y: bool = False

    status: str = "INSUFFICIENT_PAIRS"

    def to_dict(self) -> dict:
        return asdict(self)


def calculate_average_ranks(values) -> np.ndarray:
    """
    Calculate one-based ranks using average ranks for ties.

    Input must be a finite, one-dimensional numeric series.
    The original order is preserved in the output.
    """

    data = np.asarray(values, dtype=np.float64)

    if data.ndim != 1:
        raise ValueError(
            "Rank input must be one-dimensional."
        )

    if not np.all(np.isfinite(data)):
        raise ValueError(
            "Rank input contains non-finite values."
        )

    n = data.size

    ranks = np.empty(n, dtype=np.float64)

    if n == 0:
        return ranks

    order = np.argsort(data, kind="stable")

    sorted_data = data[order]

    start = 0

    while start < n:

        end = start + 1

        while (
            end < n
            and sorted_data[end] == sorted_data[start]
        ):
            end += 1

        average_rank = (start + 1 + end) / 2.0

        ranks[order[start:end]] = average_rank

        start = end

    return ranks


def _calculate_pearson_coefficient(
    x: np.ndarray,
    y: np.ndarray
) -> float | None:
    """
    Calculate Pearson correlation for finite aligned arrays.

    Shift the origin before scaling to preserve small
    representable variations around large offsets.

    Power-of-two scaling is used as an overflow fallback.
    """

    if x.size != y.size or x.size < 2:
        return None

    if not (
        np.all(np.isfinite(x))
        and np.all(np.isfinite(y))
    ):
        return None

    if (
        np.all(x == x[0])
        or np.all(y == y[0])
    ):
        return None

    def normalized_centered(values):

        with np.errstate(
            over="ignore",
            under="ignore",
            invalid="ignore",
            divide="ignore"
        ):

            # Preserve original representable differences.
            shifted = values - values[0]

            # Overflow protection for opposite extremes.
            if not np.all(np.isfinite(shifted)):

                scaled = np.ldexp(values, -1)

                shifted = scaled - scaled[0]

            if not np.all(np.isfinite(shifted)):
                return None

            scale = float(
                np.max(np.abs(shifted))
            )

            if (
                not math.isfinite(scale)
                or scale == 0.0
            ):
                return None

            # Normalize before calculating the mean.
            normalized = shifted / scale

            centered = (
                normalized - np.mean(normalized)
            )

            norm = float(
                np.linalg.norm(centered)
            )

            if (
                not math.isfinite(norm)
                or norm == 0.0
            ):
                return None

            unit = centered / norm

            if not np.all(np.isfinite(unit)):
                return None

            return unit

    unit_x = normalized_centered(x)
    unit_y = normalized_centered(y)

    if unit_x is None or unit_y is None:
        return None

    coefficient = float(
        np.dot(unit_x, unit_y)
    )

    if not math.isfinite(coefficient):
        return None

    return max(-1.0, min(1.0, coefficient))


def calculate_pairwise_correlation(
    x_values,
    y_values,
    variable_x: str = "X",
    variable_y: str = "Y",
    minimum_pairs: int = 3
) -> CorrelationPairResult:
    """
    Calculate descriptive Pearson and Spearman correlations.

    Missing and non-finite observations are excluded pairwise.
    No imputation, significance testing or causal inference
    is performed.
    """

    if (
        type(minimum_pairs) is not int
        or minimum_pairs < 3
    ):
        raise ValueError(
            "minimum_pairs must be an integer >= 3."
        )

    if (
        not isinstance(variable_x, str)
        or not variable_x.strip()
        or not isinstance(variable_y, str)
        or not variable_y.strip()
    ):
        raise ValueError(
            "Variable names must be non-empty strings."
        )

    def prepare(values):

        raw = np.asarray(values, dtype=object)

        if raw.ndim != 1:
            raise ValueError(
                "Correlation input must be one-dimensional."
            )

        data = np.empty(raw.size, dtype=np.float64)

        for index, value in enumerate(raw):

            if value is None:

                data[index] = np.nan

            elif (
                isinstance(
                    value,
                    (int, float, np.integer, np.floating)
                )
                and not isinstance(value, (bool, np.bool_))
            ):

                data[index] = float(value)

            else:

                raise TypeError(
                    "Invalid numeric observation at index "
                    + str(index)
                )

        return data

    x = prepare(x_values)
    y = prepare(y_values)

    if x.size != y.size:
        raise ValueError(
            "Correlation series must have equal lengths."
        )

    result = CorrelationPairResult(
        variable_x=variable_x,
        variable_y=variable_y,
        total_pairs=int(x.size),
        minimum_pairs=minimum_pairs
    )

    valid = np.isfinite(x) & np.isfinite(y)

    result.valid_pairs = int(np.count_nonzero(valid))

    result.excluded_pairs = (
        result.total_pairs - result.valid_pairs
    )

    if result.total_pairs > 0:

        result.valid_percentage = (
            100.0
            * result.valid_pairs
            / result.total_pairs
        )

    x_valid = x[valid]
    y_valid = y[valid]

    if result.valid_pairs > 0:

        result.constant_x = bool(
            np.all(x_valid == x_valid[0])
        )

        result.constant_y = bool(
            np.all(y_valid == y_valid[0])
        )

    if result.valid_pairs < minimum_pairs:

        result.status = "INSUFFICIENT_PAIRS"

        return result

    if result.constant_x and result.constant_y:

        result.status = "CONSTANT_BOTH"

        return result

    if result.constant_x:

        result.status = "CONSTANT_X"

        return result

    if result.constant_y:

        result.status = "CONSTANT_Y"

        return result

    result.pearson = _calculate_pearson_coefficient(
        x_valid,
        y_valid
    )

    rank_x = calculate_average_ranks(x_valid)
    rank_y = calculate_average_ranks(y_valid)

    result.spearman = _calculate_pearson_coefficient(
        rank_x,
        rank_y
    )

    if (
        result.pearson is None
        or result.spearman is None
    ):

        result.status = "NUMERICAL_ERROR"

    else:

        result.status = "OK"

    return result


# ============================================================
# END V3.5.4b.1
# ============================================================




# ============================================================
# V3.5.4b.2 - Multidimensional correlation analysis
# ============================================================

from dataclasses import field
import time


VIDEO_CORRELATION_VARIABLES = (
    "mae",
    "mae_excess",
    "robust_z",
    "magnitude_mean",
    "magnitude_median",
    "magnitude_p95",
    "mean_dx",
    "mean_dy",
    "vector_coherence",
    "active_vector_coherence",
    "interregional_direction_coherence",
    "active_percentage",
    "active_regions",
    "mean_speed_px_s",
    "median_speed_px_s",
    "p95_speed_px_s",
    "delta_seconds"
)


@dataclass
class VideoCorrelationAnalysisResult:
    """Descriptive correlation matrices for video transitions."""

    filename: str

    total_frames: int = 0
    comparisons: int = 0
    minimum_pairs: int = 3

    variables: list[str] = field(default_factory=list)

    pearson_matrix: list[list[float | None]] = field(
        default_factory=list
    )

    spearman_matrix: list[list[float | None]] = field(
        default_factory=list
    )

    valid_pairs_matrix: list[list[int]] = field(
        default_factory=list
    )

    coverage_matrix: list[list[float]] = field(
        default_factory=list
    )

    status_matrix: list[list[str]] = field(
        default_factory=list
    )

    pair_results: list[CorrelationPairResult] = field(
        default_factory=list
    )

    evaluated_pairs: int = 0
    defined_pairs: int = 0
    undefined_pairs: int = 0

    analysis_completed: bool = False
    processing_seconds: float = 0.0

    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


def analyze_video_correlations(
    integrated: IntegratedVideoAnalysisResult,
    minimum_pairs: int = 3
) -> VideoCorrelationAnalysisResult:
    """
    Calculate pairwise Pearson and Spearman matrices.

    Uses existing integrated transitions without decoding
    video frames or modifying the source analysis.

    Correlations are descriptive, not causal or inferential.
    """

    if not isinstance(
        integrated,
        IntegratedVideoAnalysisResult
    ):
        raise TypeError(
            "Expected IntegratedVideoAnalysisResult."
        )

    if (
        type(minimum_pairs) is not int
        or minimum_pairs < 3
    ):
        raise ValueError(
            "minimum_pairs must be an integer >= 3."
        )

    start = time.perf_counter()

    result = VideoCorrelationAnalysisResult(
        filename=integrated.filename,
        minimum_pairs=minimum_pairs
    )

    try:

        if not integrated.integration_completed:
            raise ValueError(
                "C01: Integration is incomplete."
            )

        if integrated.errors:
            raise ValueError(
                "C01: Integration contains errors."
            )

        n = integrated.total_frames

        if (
            type(n) is not int
            or n < 2
            or type(integrated.comparisons) is not int
            or integrated.comparisons != n - 1
            or len(integrated.transitions) != n - 1
        ):
            raise ValueError(
                "C02: Inconsistent transition counts."
            )

        variables = list(VIDEO_CORRELATION_VARIABLES)

        size = len(variables)

        series = {
            name: []
            for name in variables
        }

        previous_timestamp = None

        for index, transition in enumerate(
            integrated.transitions,
            start=1
        ):

            if not isinstance(
                transition,
                IntegratedVideoTransition
            ):
                raise TypeError(
                    "C03: Invalid transition type."
                )

            if (
                type(transition.previous_frame) is not int
                or type(transition.current_frame) is not int
                or transition.previous_frame != index - 1
                or transition.current_frame != index
            ):
                raise ValueError(
                    "C03: Invalid transition alignment."
                )

            timestamp = transition.timestamp_seconds
            delta = transition.delta_seconds

            if (
                timestamp is None
                or delta is None
                or not math.isfinite(timestamp)
                or not math.isfinite(delta)
                or delta <= 0
            ):
                raise ValueError(
                    "C04: Invalid temporal information."
                )

            if previous_timestamp is not None:

                observed_delta = (
                    timestamp - previous_timestamp
                )

                if (
                    observed_delta <= 0
                    or not math.isclose(
                        observed_delta,
                        delta,
                        rel_tol=1e-8,
                        abs_tol=1e-9
                    )
                ):
                    raise ValueError(
                        "C04: Inconsistent timestamps."
                    )

            previous_timestamp = timestamp

            for name in variables:

                series[name].append(
                    getattr(transition, name)
                )

        pearson = [
            [None for _ in range(size)]
            for _ in range(size)
        ]

        spearman = [
            [None for _ in range(size)]
            for _ in range(size)
        ]

        valid_pairs = [
            [0 for _ in range(size)]
            for _ in range(size)
        ]

        coverage = [
            [0.0 for _ in range(size)]
            for _ in range(size)
        ]

        statuses = [
            ["" for _ in range(size)]
            for _ in range(size)
        ]

        pair_results = []

        def reverse_status(status):

            if status == "CONSTANT_X":
                return "CONSTANT_Y"

            if status == "CONSTANT_Y":
                return "CONSTANT_X"

            return status

        for i in range(size):

            for j in range(i, size):

                name_x = variables[i]
                name_y = variables[j]

                pair = calculate_pairwise_correlation(
                    series[name_x],
                    series[name_y],
                    variable_x=name_x,
                    variable_y=name_y,
                    minimum_pairs=minimum_pairs
                )

                pearson[i][j] = pair.pearson
                pearson[j][i] = pair.pearson

                spearman[i][j] = pair.spearman
                spearman[j][i] = pair.spearman

                valid_pairs[i][j] = pair.valid_pairs
                valid_pairs[j][i] = pair.valid_pairs

                coverage[i][j] = pair.valid_percentage
                coverage[j][i] = pair.valid_percentage

                statuses[i][j] = pair.status

                if i != j:

                    statuses[j][i] = reverse_status(
                        pair.status
                    )

                pair_results.append(pair)

        result.total_frames = n
        result.comparisons = n - 1

        result.variables = variables

        result.pearson_matrix = pearson
        result.spearman_matrix = spearman
        result.valid_pairs_matrix = valid_pairs
        result.coverage_matrix = coverage
        result.status_matrix = statuses

        result.pair_results = pair_results

        result.evaluated_pairs = len(pair_results)

        result.defined_pairs = sum(
            pair.status == "OK"
            for pair in pair_results
        )

        result.undefined_pairs = (
            result.evaluated_pairs
            - result.defined_pairs
        )

        result.warnings.extend(
            str(warning)
            for warning in integrated.warnings
        )

        result.warnings.append(
            "Descriptive correlations only; "
            "temporal observations may be dependent."
        )

        result.warnings.append(
            "Some variables are mathematically dependent."
        )

        result.warnings.append(
            "Pairwise deletion may produce different "
            "sample sizes and non-PSD matrices."
        )

        if result.undefined_pairs:

            result.warnings.append(
                f"{result.undefined_pairs} "
                "correlation pairs are undefined "
                "or not fully computable."
            )

        result.analysis_completed = True

    except Exception as error:

        result = VideoCorrelationAnalysisResult(
            filename=integrated.filename,
            minimum_pairs=minimum_pairs,
            errors=[
                f"{type(error).__name__}: {error}"
            ]
        )

    finally:

        result.processing_seconds = round(
            time.perf_counter() - start,
            6
        )

    return result


# ============================================================
# END V3.5.4b.2
# ============================================================




# ============================================================
# V3.5.4b.3a - Adaptive event classification
# ============================================================

VIDEO_EVENT_NAMES = (
    "visual_candidate",
    "exact_duplicate",
    "zero_visual_difference",
    "temporal_gap",
    "high_motion",
    "high_regional_activity",
    "detectable_motion"
)


@dataclass(frozen=True)
class VideoEventThresholdConfig:

    motion_robust_z_threshold: float = 3.5
    regional_robust_z_threshold: float = 3.5
    iqr_multiplier: float = 1.5

    minimum_motion_excess_px: float = 0.0
    minimum_regional_excess_pct: float = 0.0
    minimum_detectable_activity_pct: float = 0.0

    minimum_valid_observations: int = 3

    def __post_init__(self):

        positive_fields = (
            "motion_robust_z_threshold",
            "regional_robust_z_threshold",
            "iqr_multiplier"
        )

        nonnegative_fields = (
            "minimum_motion_excess_px",
            "minimum_regional_excess_pct",
            "minimum_detectable_activity_pct"
        )

        for name in positive_fields + nonnegative_fields:

            value = getattr(self, name)

            if (
                isinstance(value, (bool, np.bool_))
                or not isinstance(
                    value,
                    (int, float, np.integer, np.floating)
                )
                or not math.isfinite(float(value))
            ):
                raise ValueError(
                    f"Invalid configuration: {name}"
                )

            if name in positive_fields and value <= 0:
                raise ValueError(
                    f"{name} must be positive."
                )

            if name in nonnegative_fields and value < 0:
                raise ValueError(
                    f"{name} must be nonnegative."
                )

            object.__setattr__(
                self, name, float(value)
            )

        if self.minimum_regional_excess_pct > 100:
            raise ValueError(
                "Regional excess must not exceed 100."
            )

        if self.minimum_detectable_activity_pct >= 100:
            raise ValueError(
                "Detectable activity threshold must be < 100."
            )

        if (
            type(self.minimum_valid_observations) is not int
            or self.minimum_valid_observations < 3
        ):
            raise ValueError(
                "minimum_valid_observations must be >= 3."
            )


@dataclass
class AdaptiveEventThresholdResult:

    variable_name: str

    method: str = "INSUFFICIENT_DATA"

    total_observations: int = 0
    valid_observations: int = 0
    missing_observations: int = 0

    minimum_valid_observations: int = 3

    median: float | None = None
    mad: float | None = None
    q1: float | None = None
    q3: float | None = None
    iqr: float | None = None

    robust_z_threshold: float = 3.5
    iqr_multiplier: float = 1.5
    minimum_excess: float = 0.0

    upper_threshold: float | None = None

    event_count: int = 0
    event_percentage: float | None = None

    states: list[bool | None] = field(
        default_factory=list
    )

    event_indices: list[int] = field(
        default_factory=list
    )

    def to_dict(self) -> dict:
        return asdict(self)


def classify_adaptive_high_events(
    values,
    variable_name: str = "X",
    robust_z_threshold: float = 3.5,
    iqr_multiplier: float = 1.5,
    minimum_excess: float = 0.0,
    minimum_valid_observations: int = 3
) -> AdaptiveEventThresholdResult:

    """Classify upper-tail events using descriptive thresholds."""

    if (
        not isinstance(variable_name, str)
        or not variable_name.strip()
    ):
        raise ValueError("Invalid variable name.")

    for name, value, allow_zero in (
        ("robust_z_threshold", robust_z_threshold, False),
        ("iqr_multiplier", iqr_multiplier, False),
        ("minimum_excess", minimum_excess, True)
    ):

        if (
            isinstance(value, (bool, np.bool_))
            or not isinstance(
                value,
                (int, float, np.integer, np.floating)
            )
            or not math.isfinite(float(value))
            or value < 0
            or (not allow_zero and value == 0)
        ):
            raise ValueError(f"Invalid {name}.")

    if (
        type(minimum_valid_observations) is not int
        or minimum_valid_observations < 3
    ):
        raise ValueError(
            "Invalid minimum_valid_observations."
        )

    raw = np.asarray(values, dtype=object)

    if raw.ndim != 1:
        raise ValueError(
            "Event input must be one-dimensional."
        )

    prepared = []

    for value in raw:

        if value is None:
            prepared.append(np.nan)
            continue

        if (
            isinstance(value, (bool, np.bool_))
            or not isinstance(
                value,
                (int, float, np.integer, np.floating)
            )
        ):
            raise TypeError(
                "Event observations must be numeric or None."
            )

        number = float(value)

        if math.isfinite(number) and number < 0:
            raise ValueError(
                "Event observations must be nonnegative."
            )

        prepared.append(number)

    data = np.asarray(prepared, dtype=np.float64)

    mask = np.isfinite(data)
    valid = data[mask]

    n = int(valid.size)

    result = AdaptiveEventThresholdResult(
        variable_name=variable_name,
        total_observations=int(data.size),
        valid_observations=n,
        missing_observations=int(data.size) - n,
        minimum_valid_observations=minimum_valid_observations,
        robust_z_threshold=float(robust_z_threshold),
        iqr_multiplier=float(iqr_multiplier),
        minimum_excess=float(minimum_excess),
        states=[None] * int(data.size)
    )

    if n < minimum_valid_observations:
        return result

    # Stable median for nonnegative finite values.
    def stable_median(array):

        ordered = np.sort(array)
        length = len(ordered)
        middle = length // 2

        if length % 2:
            return float(ordered[middle])

        low = float(ordered[middle - 1])
        high = float(ordered[middle])

        return low + (high - low) / 2.0

    median = stable_median(valid)

    deviations = np.abs(valid - median)

    mad = stable_median(deviations)

    q1, q3 = np.quantile(
        valid,
        [0.25, 0.75],
        method="linear"
    )

    q1 = float(q1)
    q3 = float(q3)
    iqr = q3 - q1

    result.median = median
    result.mad = mad
    result.q1 = q1
    result.q3 = q3
    result.iqr = iqr

    if np.all(valid == valid[0]):

        result.method = "CONSTANT"
        result.upper_threshold = median

        selected = np.zeros(n, dtype=bool)

    else:

        excess = valid - median

        eligible = (
            (excess > 0)
            & (excess >= minimum_excess)
        )

        with np.errstate(
            over="ignore",
            under="ignore",
            invalid="ignore",
            divide="ignore"
        ):

            if mad > 0:

                result.method = "ROBUST_Z"

                z = (excess / mad) * 0.6745

                selected = (
                    eligible
                    & (z > robust_z_threshold)
                )

                upper = (
                    median
                    + (robust_z_threshold / 0.6745) * mad
                )

            elif iqr > 0:

                result.method = "IQR_FALLBACK"

                upper = q3 + iqr_multiplier * iqr

                selected = (
                    eligible
                    & (valid > upper)
                )

            else:

                result.method = "MEDIAN_EXCESS"

                upper = median

                selected = eligible

        result.upper_threshold = (
            float(upper)
            if math.isfinite(upper)
            else None
        )

    positions = np.flatnonzero(mask)

    for position, state in zip(positions, selected):

        index = int(position)

        result.states[index] = bool(state)

        if state:
            result.event_indices.append(index)

    result.event_count = len(result.event_indices)

    result.event_percentage = (
        result.event_count / n * 100.0
    )

    return result


@dataclass
class VideoEventProfileResult:

    filename: str

    total_frames: int = 0
    comparisons: int = 0

    config: VideoEventThresholdConfig = field(
        default_factory=VideoEventThresholdConfig
    )

    event_names: list[str] = field(
        default_factory=list
    )

    frame_indices: list[int] = field(
        default_factory=list
    )

    timestamps_seconds: list[float] = field(
        default_factory=list
    )

    event_profiles: dict[str, list[bool | None]] = field(
        default_factory=dict
    )

    event_counts: dict[str, int] = field(
        default_factory=dict
    )

    valid_counts: dict[str, int] = field(
        default_factory=dict
    )

    missing_counts: dict[str, int] = field(
        default_factory=dict
    )

    event_percentages: dict[str, float | None] = field(
        default_factory=dict
    )

    motion_threshold: AdaptiveEventThresholdResult | None = None

    regional_threshold: AdaptiveEventThresholdResult | None = None

    regional_activity_percentages: list[float | None] = field(
        default_factory=list
    )

    analysis_completed: bool = False
    processing_seconds: float = 0.0

    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


def analyze_video_event_profiles(
    integrated: IntegratedVideoAnalysisResult,
    config: VideoEventThresholdConfig | None = None
) -> VideoEventProfileResult:

    """Build aligned binary event profiles without video decoding."""

    if not isinstance(
        integrated, IntegratedVideoAnalysisResult
    ):
        raise TypeError(
            "Expected IntegratedVideoAnalysisResult."
        )

    if config is None:
        config = VideoEventThresholdConfig()

    if not isinstance(config, VideoEventThresholdConfig):
        raise TypeError(
            "Expected VideoEventThresholdConfig."
        )

    start = time.perf_counter()

    result = VideoEventProfileResult(
        filename=integrated.filename,
        config=config
    )

    try:

        if (
            integrated.integration_completed is not True
            or integrated.errors
        ):
            raise ValueError(
                "EV01: Integration incomplete or invalid."
            )

        n = integrated.total_frames

        if (
            type(n) is not int
            or n < 2
            or type(integrated.comparisons) is not int
            or integrated.comparisons != n - 1
            or len(integrated.transitions) != n - 1
        ):
            raise ValueError(
                "EV02: Inconsistent transition counts."
            )

        profiles = {
            name: []
            for name in VIDEO_EVENT_NAMES
        }

        motion_values = []
        regional_values = []

        frame_indices = []
        timestamps = []

        previous_timestamp = None

        def optional_number(value, name, maximum=None):

            if value is None:
                return None

            if (
                isinstance(value, (bool, np.bool_))
                or not isinstance(
                    value,
                    (int, float, np.integer, np.floating)
                )
            ):
                raise TypeError(
                    f"EV05: Invalid numeric value: {name}"
                )

            value = float(value)

            if not math.isfinite(value):
                return None

            if value < 0:
                raise ValueError(
                    f"EV05: Negative value: {name}"
                )

            if maximum is not None and value > maximum:
                raise ValueError(
                    f"EV05: Out of range: {name}"
                )

            return value

        for index, transition in enumerate(
            integrated.transitions,
            start=1
        ):

            if not isinstance(
                transition, IntegratedVideoTransition
            ):
                raise TypeError(
                    "EV03: Invalid transition type."
                )

            if (
                type(transition.previous_frame) is not int
                or type(transition.current_frame) is not int
                or transition.previous_frame != index - 1
                or transition.current_frame != index
            ):
                raise ValueError(
                    "EV03: Invalid transition alignment."
                )

            timestamp = transition.timestamp_seconds
            delta = transition.delta_seconds

            for value in (timestamp, delta):

                if (
                    isinstance(value, (bool, np.bool_))
                    or not isinstance(
                        value,
                        (int, float, np.integer, np.floating)
                    )
                    or not math.isfinite(float(value))
                ):
                    raise ValueError(
                        "EV04: Invalid temporal information."
                    )

            timestamp = float(timestamp)
            delta = float(delta)

            if delta <= 0:
                raise ValueError(
                    "EV04: Invalid temporal interval."
                )

            if previous_timestamp is not None:

                observed_delta = (
                    timestamp - previous_timestamp
                )

                if (
                    observed_delta <= 0
                    or not math.isclose(
                        observed_delta,
                        delta,
                        rel_tol=1e-8,
                        abs_tol=1e-9
                    )
                ):
                    raise ValueError(
                        "EV04: Inconsistent timestamps."
                    )

            previous_timestamp = timestamp

            frame_indices.append(index)
            timestamps.append(timestamp)

            for name in VIDEO_EVENT_NAMES[:4]:

                state = getattr(transition, name)

                if type(state) is not bool:
                    raise TypeError(
                        f"EV06: Invalid event state: {name}"
                    )

                profiles[name].append(state)

            magnitude = optional_number(
                transition.magnitude_mean,
                "magnitude_mean"
            )

            activity = optional_number(
                transition.active_percentage,
                "active_percentage",
                maximum=100.0
            )

            motion_values.append(magnitude)

            active = transition.active_regions
            valid = transition.valid_regions
            total = transition.total_regions

            if (
                any(
                    type(value) is not int
                    for value in (active, valid, total)
                )
                or total < 1
                or total > 256
                or not 0 <= active <= valid <= total
            ):
                raise ValueError(
                    "EV07: Invalid regional counts."
                )

            regional_percentage = (
                active / valid * 100.0
                if valid > 0
                else None
            )

            regional_values.append(regional_percentage)

            profiles["detectable_motion"].append(
                None
                if activity is None
                else (
                    activity
                    > config.minimum_detectable_activity_pct
                )
            )

        motion = classify_adaptive_high_events(
            motion_values,
            variable_name="magnitude_mean",
            robust_z_threshold=config.motion_robust_z_threshold,
            iqr_multiplier=config.iqr_multiplier,
            minimum_excess=config.minimum_motion_excess_px,
            minimum_valid_observations=(
                config.minimum_valid_observations
            )
        )

        regional = classify_adaptive_high_events(
            regional_values,
            variable_name="regional_activity_percentage",
            robust_z_threshold=config.regional_robust_z_threshold,
            iqr_multiplier=config.iqr_multiplier,
            minimum_excess=config.minimum_regional_excess_pct,
            minimum_valid_observations=(
                config.minimum_valid_observations
            )
        )

        profiles["high_motion"] = list(motion.states)

        profiles["high_regional_activity"] = list(
            regional.states
        )

        result.total_frames = n
        result.comparisons = n - 1

        result.event_names = list(VIDEO_EVENT_NAMES)

        result.frame_indices = frame_indices
        result.timestamps_seconds = timestamps

        result.event_profiles = profiles

        result.motion_threshold = motion
        result.regional_threshold = regional

        result.regional_activity_percentages = regional_values

        for name, states in profiles.items():

            count = sum(state is True for state in states)

            valid_count = sum(
                state is not None
                for state in states
            )

            result.event_counts[name] = count
            result.valid_counts[name] = valid_count

            result.missing_counts[name] = (
                len(states) - valid_count
            )

            result.event_percentages[name] = (
                count / valid_count * 100.0
                if valid_count
                else None
            )

        result.warnings.extend(
            str(warning)
            for warning in integrated.warnings
        )

        result.warnings.append(
            "Exploratory statistical event classification; "
            "not a clinical diagnosis."
        )

        result.warnings.append(
            "Regional activity is normalized by valid regions; "
            "changing spatial support may affect comparability."
        )

        for threshold in (motion, regional):

            if threshold.method != "ROBUST_Z":

                result.warnings.append(
                    f"{threshold.variable_name}: "
                    f"{threshold.method}"
                )

        result.analysis_completed = True

    except Exception as error:

        result = VideoEventProfileResult(
            filename=integrated.filename,
            config=config,
            errors=[
                f"{type(error).__name__}: {error}"
            ]
        )

    finally:

        result.processing_seconds = round(
            time.perf_counter() - start,
            6
        )

    return result


# ============================================================
# END V3.5.4b.3a
# ============================================================




# ============================================================
# V3.5.4b.3b - Binary event concordance
# ============================================================

@dataclass
class EventConcordancePairResult:

    event_a: str
    event_b: str

    total_pairs: int = 0
    valid_pairs: int = 0
    excluded_pairs: int = 0

    valid_percentage: float = 0.0

    minimum_pairs: int = 3

    n11: int = 0
    n10: int = 0
    n01: int = 0
    n00: int = 0

    event_a_count: int = 0
    event_b_count: int = 0

    event_a_percentage: float | None = None
    event_b_percentage: float | None = None

    phi: float | None = None
    jaccard: float | None = None

    observed_agreement_percentage: float | None = None

    probability_b_given_a: float | None = None
    probability_a_given_b: float | None = None

    constant_a: bool = False
    constant_b: bool = False

    status: str = "INSUFFICIENT_PAIRS"

    def to_dict(self) -> dict:
        return asdict(self)


def calculate_event_concordance(
    a_values,
    b_values,
    event_a: str = "A",
    event_b: str = "B",
    minimum_pairs: int = 3
) -> EventConcordancePairResult:

    """Calculate descriptive concordance for aligned binary events.

    None represents an undefined observation. Only bool and
    numpy.bool_ are accepted as defined event states.

    Pairwise deletion is applied before contingency counts.
    """

    if (
        type(minimum_pairs) is not int
        or minimum_pairs < 3
    ):
        raise ValueError(
            "minimum_pairs must be an integer >= 3."
        )

    for name in (event_a, event_b):

        if (
            not isinstance(name, str)
            or not name.strip()
        ):
            raise ValueError(
                "Event names must be nonempty strings."
            )

    def prepare(values):

        raw = np.asarray(values, dtype=object)

        if raw.ndim != 1:
            raise ValueError(
                "Event input must be one-dimensional."
            )

        prepared = []

        for value in raw:

            if value is None:
                prepared.append(None)

            elif isinstance(value, (bool, np.bool_)):
                prepared.append(bool(value))

            else:
                raise TypeError(
                    "Event states must be bool or None."
                )

        return prepared

    a = prepare(a_values)
    b = prepare(b_values)

    if len(a) != len(b):
        raise ValueError(
            "Event profiles must have equal lengths."
        )

    result = EventConcordancePairResult(
        event_a=event_a,
        event_b=event_b,
        total_pairs=len(a),
        minimum_pairs=minimum_pairs
    )

    # Contingency counts using only defined pairs.

    for state_a, state_b in zip(a, b):

        if state_a is None or state_b is None:
            continue

        if state_a and state_b:
            result.n11 += 1

        elif state_a:
            result.n10 += 1

        elif state_b:
            result.n01 += 1

        else:
            result.n00 += 1

    n11 = result.n11
    n10 = result.n10
    n01 = result.n01
    n00 = result.n00

    n = n11 + n10 + n01 + n00

    result.valid_pairs = n
    result.excluded_pairs = len(a) - n

    result.valid_percentage = (
        n / len(a) * 100.0
        if a else 0.0
    )

    a_positive = n11 + n10
    a_negative = n01 + n00

    b_positive = n11 + n01
    b_negative = n10 + n00

    result.event_a_count = a_positive
    result.event_b_count = b_positive

    if n > 0:

        result.constant_a = (
            a_positive == 0
            or a_negative == 0
        )

        result.constant_b = (
            b_positive == 0
            or b_negative == 0
        )

        result.event_a_percentage = (
            a_positive / n * 100.0
        )

        result.event_b_percentage = (
            b_positive / n * 100.0
        )

    # Counts and prevalence are retained even when the
    # minimum sample requirement is not satisfied.

    if n < minimum_pairs:

        result.status = "INSUFFICIENT_PAIRS"

        return result

    # Observed agreement.

    result.observed_agreement_percentage = (
        (n11 + n00) / n * 100.0
    )

    # Jaccard similarity.

    union = n11 + n10 + n01

    if union > 0:

        result.jaccard = n11 / union

    # Directional conditional probabilities.

    if a_positive > 0:

        result.probability_b_given_a = (
            n11 / a_positive
        )

    if b_positive > 0:

        result.probability_a_given_b = (
            n11 / b_positive
        )

    # Phi is undefined when either marginal is constant.

    if result.constant_a and result.constant_b:

        result.status = "CONSTANT_BOTH"

    elif result.constant_a:

        result.status = "CONSTANT_A"

    elif result.constant_b:

        result.status = "CONSTANT_B"

    else:

        denominator = math.sqrt(
            a_positive
            * a_negative
            * b_positive
            * b_negative
        )

        numerator = n11 * n00 - n10 * n01

        coefficient = numerator / denominator

        if not math.isfinite(coefficient):

            result.status = "NUMERICAL_ERROR"

        else:

            result.phi = max(
                -1.0,
                min(1.0, coefficient)
            )

            result.status = "OK"

    return result


# ============================================================
# END V3.5.4b.3b
# ============================================================




# ============================================================
# V3.5.4b.3c - Integrated event concordance
# ============================================================

VIDEO_EVENT_CONCORDANCE_PAIRS = (
    (
        "EC01",
        "visual_candidate",
        "high_motion"
    ),
    (
        "EC02",
        "visual_candidate",
        "high_regional_activity"
    ),
    (
        "EC03",
        "visual_candidate",
        "temporal_gap"
    ),
    (
        "EC04",
        "exact_duplicate",
        "zero_visual_difference"
    ),
    (
        "EC05",
        "exact_duplicate",
        "detectable_motion"
    ),
    (
        "EC06",
        "high_motion",
        "high_regional_activity"
    )
)


@dataclass
class VideoEventConcordanceResult:

    filename: str

    total_frames: int = 0
    comparisons: int = 0
    minimum_pairs: int = 3

    config: VideoEventThresholdConfig | None = None

    event_names: list[str] = field(default_factory=list)

    frame_indices: list[int] = field(default_factory=list)

    timestamps_seconds: list[float] = field(
        default_factory=list
    )

    pair_results: dict[str, EventConcordancePairResult] = field(
        default_factory=dict
    )

    coincident_frame_indices: dict[str, list[int]] = field(
        default_factory=dict
    )

    only_a_frame_indices: dict[str, list[int]] = field(
        default_factory=dict
    )

    only_b_frame_indices: dict[str, list[int]] = field(
        default_factory=dict
    )

    excluded_frame_indices: dict[str, list[int]] = field(
        default_factory=dict
    )

    evaluated_pairs: int = 0

    defined_phi_pairs: int = 0
    undefined_phi_pairs: int = 0

    defined_jaccard_pairs: int = 0
    undefined_jaccard_pairs: int = 0

    analysis_completed: bool = False

    processing_seconds: float = 0.0

    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


def analyze_video_event_concordance(
    profiles: VideoEventProfileResult,
    minimum_pairs: int = 3
) -> VideoEventConcordanceResult:

    """Evaluate predefined concordance relations.

    No video decoding or event reclassification is performed.
    Frame indices refer to the current frame of each transition.
    Undefined event states are excluded pairwise.
    """

    from copy import deepcopy

    if not isinstance(profiles, VideoEventProfileResult):
        raise TypeError(
            "Expected VideoEventProfileResult."
        )

    if (
        type(minimum_pairs) is not int
        or minimum_pairs < 3
    ):
        raise ValueError(
            "minimum_pairs must be an integer >= 3."
        )

    start = time.perf_counter()

    result = VideoEventConcordanceResult(
        filename=profiles.filename,
        minimum_pairs=minimum_pairs
    )

    try:

        # EC-V01: completed input.

        if (
            profiles.analysis_completed is not True
            or profiles.errors
        ):
            raise ValueError(
                "EC-V01: Event profile analysis incomplete."
            )

        if not isinstance(
            profiles.config,
            VideoEventThresholdConfig
        ):
            raise TypeError(
                "EC-V01: Invalid threshold configuration."
            )

        # EC-V02: frame and transition counts.

        n = profiles.total_frames
        comparisons = profiles.comparisons

        if (
            type(n) is not int
            or n < 2
            or type(comparisons) is not int
            or comparisons != n - 1
        ):
            raise ValueError(
                "EC-V02: Inconsistent transition counts."
            )

        # EC-V03: frame alignment.

        if (
            not isinstance(profiles.frame_indices, list)
            or len(profiles.frame_indices) != comparisons
        ):
            raise ValueError(
                "EC-V03: Invalid frame index count."
            )

        for expected, observed in enumerate(
            profiles.frame_indices,
            start=1
        ):

            if (
                type(observed) is not int
                or observed != expected
            ):
                raise ValueError(
                    "EC-V03: Invalid frame alignment."
                )

        # EC-V04: timestamp alignment.

        if (
            not isinstance(
                profiles.timestamps_seconds, list
            )
            or len(profiles.timestamps_seconds)
            != comparisons
        ):
            raise ValueError(
                "EC-V04: Invalid timestamp count."
            )

        timestamps = []
        previous_timestamp = None

        for value in profiles.timestamps_seconds:

            if (
                isinstance(value, (bool, np.bool_))
                or not isinstance(
                    value,
                    (int, float, np.integer, np.floating)
                )
                or not math.isfinite(float(value))
            ):
                raise ValueError(
                    "EC-V04: Invalid timestamp."
                )

            timestamp = float(value)

            if (
                previous_timestamp is not None
                and timestamp <= previous_timestamp
            ):
                raise ValueError(
                    "EC-V04: Non-increasing timestamps."
                )

            timestamps.append(timestamp)
            previous_timestamp = timestamp

        # EC-V05: event schema.

        expected_names = list(VIDEO_EVENT_NAMES)
        expected_keys = set(expected_names)

        if profiles.event_names != expected_names:
            raise ValueError(
                "EC-V05: Unexpected event names or order."
            )

        mappings = (
            profiles.event_profiles,
            profiles.event_counts,
            profiles.valid_counts,
            profiles.missing_counts,
            profiles.event_percentages
        )

        for mapping in mappings:

            if (
                not isinstance(mapping, dict)
                or set(mapping) != expected_keys
            ):
                raise ValueError(
                    "EC-V05: Invalid event mapping."
                )

        # EC-V06: event state validation.

        for name in expected_names:

            states = profiles.event_profiles[name]

            if (
                not isinstance(states, list)
                or len(states) != comparisons
            ):
                raise ValueError(
                    f"EC-V06: Invalid profile length: {name}"
                )

            for state in states:

                if state is not None and type(state) is not bool:
                    raise TypeError(
                        f"EC-V06: Invalid event state: {name}"
                    )

                if (
                    name in VIDEO_EVENT_NAMES[:4]
                    and state is None
                ):
                    raise ValueError(
                        f"EC-V06: Undefined base event: {name}"
                    )

            # EC-V07: count and prevalence consistency.

            positive = sum(
                state is True for state in states
            )

            valid = sum(
                state is not None for state in states
            )

            missing = comparisons - valid

            for observed, expected in (
                (profiles.event_counts[name], positive),
                (profiles.valid_counts[name], valid),
                (profiles.missing_counts[name], missing)
            ):

                if (
                    type(observed) is not int
                    or observed != expected
                ):
                    raise ValueError(
                        f"EC-V07: Inconsistent event counts: {name}"
                    )

            percentage = profiles.event_percentages[name]

            if valid == 0:

                if percentage is not None:
                    raise ValueError(
                        f"EC-V07: Invalid prevalence: {name}"
                    )

            else:

                expected_percentage = positive / valid * 100.0

                if (
                    isinstance(percentage, (bool, np.bool_))
                    or not isinstance(
                        percentage,
                        (int, float, np.integer, np.floating)
                    )
                    or not math.isfinite(float(percentage))
                    or not math.isclose(
                        float(percentage),
                        expected_percentage,
                        rel_tol=1e-10,
                        abs_tol=1e-10
                    )
                ):
                    raise ValueError(
                        f"EC-V07: Inconsistent prevalence: {name}"
                    )

        # EC-V08: adaptive threshold state consistency.

        for name, threshold in (
            ("high_motion", profiles.motion_threshold),
            (
                "high_regional_activity",
                profiles.regional_threshold
            )
        ):

            if not isinstance(
                threshold,
                AdaptiveEventThresholdResult
            ):
                raise TypeError(
                    f"EC-V08: Missing adaptive threshold: {name}"
                )

            if (
                threshold.total_observations != comparisons
                or threshold.states
                != profiles.event_profiles[name]
                or threshold.event_count
                != profiles.event_counts[name]
                or threshold.event_indices
                != [
                    i for i, state in enumerate(
                        profiles.event_profiles[name]
                    )
                    if state is True
                ]
            ):
                raise ValueError(
                    f"EC-V08: Inconsistent threshold states: {name}"
                )

        # Evaluate predefined relations.

        pair_results = {}
        coincident = {}
        only_a = {}
        only_b = {}
        excluded = {}

        for relation_id, name_a, name_b in (
            VIDEO_EVENT_CONCORDANCE_PAIRS
        ):

            a = profiles.event_profiles[name_a]
            b = profiles.event_profiles[name_b]

            pair = calculate_event_concordance(
                a,
                b,
                event_a=name_a,
                event_b=name_b,
                minimum_pairs=minimum_pairs
            )

            pair_results[relation_id] = pair

            coincident[relation_id] = []
            only_a[relation_id] = []
            only_b[relation_id] = []
            excluded[relation_id] = []

            for frame, state_a, state_b in zip(
                profiles.frame_indices, a, b
            ):

                if state_a is None or state_b is None:

                    excluded[relation_id].append(frame)

                elif state_a and state_b:

                    coincident[relation_id].append(frame)

                elif state_a:

                    only_a[relation_id].append(frame)

                elif state_b:

                    only_b[relation_id].append(frame)

            # EC-V09: consistency between counts and indices.

            if (
                len(coincident[relation_id]) != pair.n11
                or len(only_a[relation_id]) != pair.n10
                or len(only_b[relation_id]) != pair.n01
                or len(excluded[relation_id])
                != pair.excluded_pairs
                or pair.total_pairs != comparisons
                or pair.valid_pairs + pair.excluded_pairs
                != comparisons
                # PF03: contingency count consistency.
                or (
                    pair.n11
                    + pair.n10
                    + pair.n01
                    + pair.n00
                    != pair.valid_pairs
                )
            ):
                raise RuntimeError(
                    f"EC-V09: Concordance mismatch: {relation_id}"
                )

        # Publish results only after successful validation.

        result.total_frames = n
        result.comparisons = comparisons

        result.config = deepcopy(profiles.config)

        result.event_names = list(expected_names)
        result.frame_indices = list(profiles.frame_indices)
        result.timestamps_seconds = timestamps

        result.pair_results = pair_results

        result.coincident_frame_indices = coincident
        result.only_a_frame_indices = only_a
        result.only_b_frame_indices = only_b
        result.excluded_frame_indices = excluded

        result.evaluated_pairs = len(pair_results)

        result.defined_phi_pairs = sum(
            pair.phi is not None
            for pair in pair_results.values()
        )

        result.undefined_phi_pairs = (
            result.evaluated_pairs
            - result.defined_phi_pairs
        )

        result.defined_jaccard_pairs = sum(
            pair.jaccard is not None
            for pair in pair_results.values()
        )

        result.undefined_jaccard_pairs = (
            result.evaluated_pairs
            - result.defined_jaccard_pairs
        )

        result.warnings.extend(
            str(warning)
            for warning in profiles.warnings
        )

        result.warnings.append(
            "Descriptive event concordance only; "
            "temporal observations may be dependent."
        )

        result.warnings.append(
            "High observed agreement may reflect "
            "the predominance of absent events."
        )

        result.warnings.append(
            "Adaptive event thresholds are video-specific."
        )

        if result.undefined_phi_pairs:

            result.warnings.append(
                f"{result.undefined_phi_pairs} "
                "Phi coefficients are undefined."
            )

        if result.undefined_jaccard_pairs:

            result.warnings.append(
                f"{result.undefined_jaccard_pairs} "
                "Jaccard coefficients are undefined."
            )

        if pair_results["EC04"].n10:

            result.warnings.append(
                "EC04: Exact duplicates with nonzero visual "
                "difference require consistency review."
            )

        if pair_results["EC05"].n11:

            result.warnings.append(
                "EC05: Exact duplicates with detectable motion "
                "require consistency review."
            )

        result.analysis_completed = True

    except Exception as error:

        result = VideoEventConcordanceResult(
            filename=profiles.filename,
            minimum_pairs=minimum_pairs,
            errors=[
                f"{type(error).__name__}: {error}"
            ]
        )

    finally:

        result.processing_seconds = round(
            time.perf_counter() - start,
            6
        )

    return result


# ============================================================
# END V3.5.4b.3c
# ============================================================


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
