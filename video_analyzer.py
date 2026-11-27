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

    def to_dict(self):
        return asdict(self)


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
                timestamps[index]
                - timestamps[index - 1]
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

                    delta = (
                        timestamp
                        - timestamps[current_index - 1]
                    )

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

            delta = (
                timestamp - timestamps[i - 1]
            )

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
