
"""
Cube Simulator - Spatial Sweep Editor
Version 0.1.0

Independent spatial sweep video editor.
Stage 1: Video loading, preview and frame selection.
"""

import sys
import threading
import queue
import unicodedata
import re
import tkinter as tk
from tkinter import filedialog, messagebox
from pathlib import Path
from fractions import Fraction

import cv2
import customtkinter as ctk
from PIL import Image, ImageTk

from spatial_sweep_processing import probe_video
from spatial_sweep_processing import calculate_output_size
from spatial_sweep_processing import export_spatial_sweep
from spatial_sweep_masks import SpatialSweepMasks
from roi_editor import select_square_roi


class SpatialSweepEditor(ctk.CTk):

    VERSION = "0.4.1"

    def __init__(self):

        super().__init__()

        self.title(
            f"Cube Simulator - Spatial Sweep Editor V{self.VERSION}"
        )

        self.geometry("1200x850")
        self.minsize(1050, 700)

        self.source = None
        self.cap = None
        self.info = None

        self.total_frames = 0
        self.current_frame = 0
        self.start_frame = 0
        self.end_frame = 0

        self.fps = 24.0

        self.crop_roi = None

        self.roi_var = tk.StringVar(
            master=self,
            value="ROI: imagen original"
        )

        self.frame_bgr = None
        self.preview_image = None

        self.playing = False
        self.play_job = None
        self.resize_job = None
        self.slider_updating = False

        self.source_var = tk.StringVar(
            value="Ningun video seleccionado"
        )

        self.info_var = tk.StringVar(
            value="Resolucion: -- | Frames: -- | FPS: --"
        )

        self.frame_var = tk.StringVar(
            value="Frame: -- / --"
        )

        self.start_var = tk.StringVar(value="0")
        self.end_var = tk.StringVar(value="0")

        self.range_var = tk.StringVar(
            value="Frames seleccionados: --"
        )

        self.status_var = tk.StringVar(
            value="Seleccione un video para comenzar."
        )

        self.scale_mode_var = tk.StringVar(
            master=self,
            value="auto"
        )

        self.output_info_var = tk.StringVar(
            master=self,
            value="Seleccione un video."
        )

        self.exporting = False
        self.export_queue = queue.Queue()
        self.export_window = None

        self._build_interface()

        self.mask_editor = SpatialSweepMasks(self)

        self._build_roi_toolbar()

        self._build_output_toolbar()

        self.protocol("WM_DELETE_WINDOW", self._close)

    def _build_interface(self):

        self.grid_columnconfigure(0, weight=1)
        self.grid_columnconfigure(1, weight=0)
        self.grid_rowconfigure(2, weight=1)

        self.tools_panel = ctk.CTkScrollableFrame(
            self,
            width=220,
            corner_radius=8
        )

        self.tools_panel.grid(
            row=2,
            column=1,
            padx=(0, 15),
            pady=5,
            sticky="nsew"
        )

        self.tools_panel.grid_columnconfigure(
            0, weight=1
        )

        # Header

        header = ctk.CTkFrame(self)
        header.grid(
            row=0, column=0,
            columnspan=2,
            padx=15, pady=(15, 5),
            sticky="ew"
        )

        header.grid_columnconfigure(1, weight=1)

        ctk.CTkButton(
            header,
            text="Cargar video",
            width=150,
            command=self._open_video
        ).grid(row=0, column=0, padx=10, pady=10)

        ctk.CTkEntry(
            header,
            textvariable=self.source_var,
            state="readonly"
        ).grid(
            row=0, column=1,
            padx=(0, 10), pady=10,
            sticky="ew"
        )

        # Video information

        ctk.CTkLabel(
            self,
            textvariable=self.info_var,
            anchor="w"
        ).grid(
            row=1, column=0,
            columnspan=2,
            padx=20, pady=5,
            sticky="ew"
        )

        # Preview area

        self.canvas = tk.Canvas(
            self,
            background="#101010",
            highlightthickness=0
        )

        self.canvas.grid(
            row=2, column=0,
            padx=15, pady=5,
            sticky="nsew"
        )

        self.canvas.bind(
            "<Configure>",
            self._schedule_resize
        )

        # Navigation

        navigation = ctk.CTkFrame(self)

        navigation.grid(
            row=3, column=0,
            columnspan=2,
            padx=15, pady=5,
            sticky="ew"
        )

        navigation.grid_columnconfigure(0, weight=1)

        self.slider = ctk.CTkSlider(
            navigation,
            from_=0,
            to=1,
            number_of_steps=1,
            command=self._slider_changed,
            state="disabled"
        )

        self.slider.grid(
            row=0, column=0,
            padx=15, pady=(8, 2),
            sticky="ew"
        )

        ctk.CTkLabel(
            navigation,
            textvariable=self.frame_var
        ).grid(row=1, column=0, pady=1)

        buttons = ctk.CTkFrame(
            navigation,
            fg_color="transparent"
        )

        buttons.grid(row=2, column=0, pady=(1, 4))

        self.navigation_buttons = []

        controls = [
            ("|<", lambda: self._go_to_frame(0)),
            ("-10", lambda: self._step(-10)),
            ("-1", lambda: self._step(-1)),
            ("Reproducir", self._toggle_playback),
            ("+1", lambda: self._step(1)),
            ("+10", lambda: self._step(10)),
            (">|", self._go_to_last),
        ]

        for column, (label, command) in enumerate(controls):

            button = ctk.CTkButton(
                buttons,
                text=label,
                width=110 if column == 3 else 65,
                command=command,
                state="disabled"
            )

            button.grid(
                row=0, column=column,
                padx=4, pady=2
            )

            self.navigation_buttons.append(button)

            if column == 3:
                self.play_button = button

        # Frame selection

        selection = ctk.CTkFrame(self)

        selection.grid(
            row=4, column=0,
            columnspan=2,
            padx=15, pady=5,
            sticky="ew"
        )

        selection.grid_columnconfigure(6, weight=1)

        ctk.CTkLabel(
            selection,
            text="Frame inicial:"
        ).grid(row=0, column=0, padx=10, pady=10)

        self.start_entry = ctk.CTkEntry(
            selection,
            width=80,
            textvariable=self.start_var
        )

        self.start_entry.grid(row=0, column=1, padx=5)

        self.mark_start_button = ctk.CTkButton(
            selection,
            text="Marcar inicio",
            width=120,
            command=self._mark_start,
            state="disabled"
        )

        self.mark_start_button.grid(
            row=0, column=2, padx=5
        )

        ctk.CTkLabel(
            selection,
            text="Frame final:"
        ).grid(row=0, column=3, padx=10)

        self.end_entry = ctk.CTkEntry(
            selection,
            width=80,
            textvariable=self.end_var
        )

        self.end_entry.grid(row=0, column=4, padx=5)

        self.mark_end_button = ctk.CTkButton(
            selection,
            text="Marcar final",
            width=120,
            command=self._mark_end,
            state="disabled"
        )

        self.mark_end_button.grid(
            row=0, column=5, padx=5
        )

        self.reset_button = ctk.CTkButton(
            selection,
            text="Restablecer rango",
            width=140,
            command=self._reset_range,
            state="disabled"
        )

        self.reset_button.grid(
            row=0, column=6, padx=10, pady=10,
            sticky="e"
        )

        self.start_entry.bind(
            "<Return>", self._apply_entries
        )

        self.end_entry.bind(
            "<Return>", self._apply_entries
        )

        ctk.CTkLabel(
            selection,
            textvariable=self.range_var
        ).grid(
            row=1, column=0,
            columnspan=7,
            pady=(0, 10)
        )

        # Status bar

        ctk.CTkLabel(
            self,
            textvariable=self.status_var,
            anchor="w"
        ).grid(
            row=5, column=0,
            columnspan=2,
            padx=20, pady=(5, 10),
            sticky="ew"
        )

    def _open_video(self):

        self._pause()

        path = filedialog.askopenfilename(
            parent=self,
            title="Seleccionar video de barrido",
            filetypes=[
                ("Videos", "*.avi *.mp4 *.wmv *.mov *.mkv"),
                ("AVI", "*.avi"),
                ("Todos los archivos", "*.*"),
            ]
        )

        if path:
            self._load_video(path)

    def _load_video(self, path):

        self._pause()

        new_cap = None

        try:

            self.status_var.set("Analizando video...")
            self.update_idletasks()

            source = Path(path).resolve()

            info = probe_video(source)

            new_cap = cv2.VideoCapture(str(source))

            if not new_cap.isOpened():
                raise RuntimeError(
                    "No se pudo abrir el video."
                )

            ok, frame = new_cap.read()

            if not ok or frame is None:
                raise RuntimeError(
                    "No se pudo leer el primer frame."
                )

            if frame.shape[:2] != (
                info["height"], info["width"]
            ):
                raise RuntimeError(
                    "Las dimensiones decodificadas no "
                    "coinciden con FFprobe."
                )

        except Exception as exc:

            if new_cap is not None:
                new_cap.release()

            self.status_var.set("Error al cargar video.")

            messagebox.showerror(
                "Error",
                str(exc),
                parent=self
            )

            return

        if self.cap is not None:
            self.cap.release()

        self.cap = new_cap
        self.source = source
        self.info = info

        self.total_frames = info["frames"]
        self.fps = float(Fraction(info["fps"]))

        self.current_frame = 0
        self.start_frame = 0
        self.end_frame = self.total_frames - 1

        self.frame_bgr = frame

        self.crop_roi = None

        self.roi_var.set("ROI: imagen original")

        self.mask_editor.reset_for_video()

        self.output_original_radio.configure(
            state="normal"
        )

        self.output_auto_radio.configure(
            state="normal"
        )

        self.export_button.configure(
            state="normal"
        )

        self.roi_select_button.configure(
            state="normal"
        )

        self.roi_reset_button.configure(
            state="disabled"
        )

        self.source_var.set(str(source))

        self.info_var.set(
            f"Resolucion: {info['width']} x {info['height']} px"
            f" | Frames: {self.total_frames}"
            f" | FPS: {self.fps:.3f}"
            f" | Codec: {info['codec']}"
            f" | SAR: {info['sar']}"
            f" | DAR: {info['dar']}"
        )

        self.slider.configure(
            from_=0,
            to=max(1, self.total_frames - 1),
            number_of_steps=max(1, self.total_frames - 1),
            state="normal"
        )

        for button in self.navigation_buttons:
            button.configure(state="normal")

        self.mark_start_button.configure(state="normal")
        self.mark_end_button.configure(state="normal")
        self.reset_button.configure(state="normal")

        self._refresh_frame_controls()
        self._refresh_range()
        self._render_preview()

        self.status_var.set("Video cargado correctamente.")

    def _get_sar(self):

        if self.info is None:
            return 1.0

        try:

            sar = self.info.get("sar", "1:1")
            numerator, denominator = sar.split(":")

            ratio = float(numerator) / float(denominator)

            return ratio if ratio > 0 else 1.0

        except (ValueError, ZeroDivisionError, AttributeError):

            return 1.0




    def _build_output_toolbar(self):

        toolbar = ctk.CTkFrame(
            self.tools_panel
        )

        toolbar.grid(
            row=2,
            column=0,
            padx=4,
            pady=(0, 8),
            sticky="ew"
        )

        toolbar.grid_columnconfigure(
            0, weight=1
        )

        ctk.CTkLabel(
            toolbar,
            text="03 - CONFIGURACION DE SALIDA",
            wraplength=190,
            font=ctk.CTkFont(
                size=13,
                weight="bold"
            )
        ).grid(
            row=0,
            column=0,
            padx=8,
            pady=(10, 8)
        )

        self.output_original_radio = ctk.CTkRadioButton(
            toolbar,
            text="Original del ROI",
            variable=self.scale_mode_var,
            value="original",
            command=self._refresh_output_info,
            state="disabled"
        )

        self.output_original_radio.grid(
            row=1,
            column=0,
            padx=10,
            pady=6,
            sticky="w"
        )

        self.output_auto_radio = ctk.CTkRadioButton(
            toolbar,
            text="Automatica (max. 511 px)",
            variable=self.scale_mode_var,
            value="auto",
            command=self._refresh_output_info,
            state="disabled"
        )

        self.output_auto_radio.grid(
            row=2,
            column=0,
            padx=10,
            pady=6,
            sticky="w"
        )

        ctk.CTkLabel(
            toolbar,
            textvariable=self.output_info_var,
            justify="left",
            anchor="w",
            wraplength=190
        ).grid(
            row=3,
            column=0,
            padx=10,
            pady=(8, 12),
            sticky="ew"
        )



        self.export_button = ctk.CTkButton(
            toolbar,
            text="Exportar AVI/MJPEG",
            command=self._export_video,
            state="disabled",
            height=36
        )

        self.export_button.grid(
            row=4,
            column=0,
            padx=8,
            pady=(0, 12),
            sticky="ew"
        )



    def _suggest_export_filename(self):

        _, _, out_w, out_h = (
            self._get_output_dimensions()
        )

        name = unicodedata.normalize(
            "NFKD",
            self.source.stem
        )

        name = name.encode(
            "ascii", "ignore"
        ).decode("ascii")

        name = re.sub(
            r"[^A-Za-z0-9_-]+",
            "_",
            name
        ).strip("_")

        if not name:
            name = "Video"

        return (
            f"{name}_Spatial_"
            f"{out_w}x{out_h}_"
            f"F{self.start_frame}-"
            f"F{self.end_frame}.avi"
        )


    def _export_video(self):

        if self.source is None:
            return

        if self.exporting:
            return

        self._pause()

        destination = filedialog.asksaveasfilename(
            parent=self,
            title="Exportar barrido espacial",
            initialdir=str(self.source.parent),
            initialfile=self._suggest_export_filename(),
            defaultextension=".avi",
            filetypes=[
                ("Video AVI/MJPEG", "*.avi")
            ]
        )

        if not destination:
            return

        destination = Path(destination).resolve()

        if destination == self.source.resolve():

            messagebox.showerror(
                "Exportacion",
                "No se puede sobrescribir el video original.",
                parent=self
            )

            return

        if destination.exists():

            messagebox.showerror(
                "Exportacion",
                "El archivo ya existe. Seleccione otro nombre.",
                parent=self
            )

            return

        if destination.suffix.lower() != ".avi":

            messagebox.showerror(
                "Exportacion",
                "La extension debe ser AVI.",
                parent=self
            )

            return

        if not re.fullmatch(
            r"[A-Za-z0-9_-]+",
            destination.stem
        ):

            messagebox.showerror(
                "Nombre incompatible",
                "Utilice letras sin tildes, numeros, "
                "guiones o guiones bajos.",
                parent=self
            )

            return

        # Snapshot de todos los parametros.
        # No acceder a widgets desde el hilo FFmpeg.

        parameters = {
            "source": str(self.source),
            "destination": str(destination),
            "start_frame": int(self.start_frame),
            "end_frame": int(self.end_frame),
            "crop_roi": (
                tuple(self.crop_roi)
                if self.crop_roi is not None
                else None
            ),
            "masks": [
                tuple(rect)
                for rect in self.get_roi_masks()
            ],
            "scale_mode": self.scale_mode_var.get(),
            "reverse": False,
            "mask_coordinates": "roi",
        }

        self.exporting = True

        self.export_button.configure(
            state="disabled"
        )

        self.status_var.set(
            "Exportando video AVI/MJPEG..."
        )

        self._show_export_progress()

        worker = threading.Thread(
            target=self._export_worker,
            args=(parameters,),
            daemon=False
        )

        try:

            worker.start()

        except Exception as exc:

            self.export_queue.put(
                ("error", str(exc))
            )

        self.after(
            150,
            self._poll_export_result
        )


    def _show_export_progress(self):

        window = ctk.CTkToplevel(self)

        self.export_window = window

        window.title("Exportando barrido espacial")
        window.geometry("440x210")
        window.resizable(False, False)
        window.transient(self)

        window.protocol(
            "WM_DELETE_WINDOW",
            lambda: None
        )

        ctk.CTkLabel(
            window,
            text="Procesando video AVI/MJPEG",
            font=ctk.CTkFont(
                size=17,
                weight="bold"
            )
        ).pack(
            pady=(25, 12)
        )

        ctk.CTkLabel(
            window,
            text=(
                "Aplicando rango, ROI, mascaras "
                "y resolucion de salida."
            ),
            wraplength=380
        ).pack(
            padx=20,
            pady=5
        )

        self.export_progress = ctk.CTkProgressBar(
            window,
            width=350,
            mode="indeterminate"
        )

        self.export_progress.pack(
            pady=15
        )

        self.export_progress.start()

        ctk.CTkLabel(
            window,
            text="Espere hasta finalizar el procesamiento."
        ).pack(
            pady=5
        )

        window.update_idletasks()
        window.grab_set()


    def _export_worker(self, parameters):

        try:

            result = export_spatial_sweep(
                **parameters
            )

            self.export_queue.put(
                ("success", result)
            )

        except Exception as exc:

            self.export_queue.put(
                ("error", str(exc))
            )


    def _poll_export_result(self):

        try:

            status, payload = (
                self.export_queue.get_nowait()
            )

        except queue.Empty:

            self.after(
                150,
                self._poll_export_result
            )

            return

        self.exporting = False

        if self.export_window is not None:

            self.export_progress.stop()

            self.export_window.grab_release()

            self.export_window.destroy()

            self.export_window = None

        self.export_button.configure(
            state="normal"
        )

        if status == "error":

            self.status_var.set(
                "Error durante la exportacion."
            )

            messagebox.showerror(
                "Error de exportacion",
                payload,
                parent=self
            )

            return

        self._show_export_result(payload)


    def _show_export_result(self, result):

        output = result["exported"]

        checks = result["checks"]

        passed = sum(
            bool(value)
            for value in checks.values()
        )

        total = len(checks)

        report = (
            f"Archivo: {Path(result['destination']).name}\n\n"
            f"Resolucion: {output['width']} x "
            f"{output['height']} px\n"
            f"Frames: {output['frames']}\n"
            f"FPS: {output['fps']}\n"
            f"Codec: {output['codec']}\n"
            f"FourCC: {output['fourcc']}\n"
            f"SAR: {output['sar']}\n"
            f"DAR: {output['dar']}\n"
            f"Mascaras: {result['masks_applied']}\n"
            f"Comprobaciones: {passed}/{total}\n\n"
            f"Destino:\n{result['destination']}"
        )

        print(report)

        if result["validated"]:

            self.status_var.set(
                "Exportacion AVI/MJPEG completada."
            )

            messagebox.showinfo(
                "Exportacion satisfactoria",
                report,
                parent=self
            )

        else:

            failed = [
                name
                for name, value in checks.items()
                if not value
            ]

            self.status_var.set(
                "Exportacion con advertencias."
            )

            messagebox.showwarning(
                "Validacion incompleta",
                report
                + "\n\nComprobaciones fallidas: "
                + ", ".join(failed),
                parent=self
            )


    def _get_output_dimensions(self):

        if self.info is None:
            return None

        if self.crop_roi is not None:

            _, _, width, height = self.crop_roi

        else:

            width = self.info["width"]
            height = self.info["height"]

        out_w, out_h = calculate_output_size(
            width,
            height,
            self.scale_mode_var.get()
        )

        return width, height, out_w, out_h


    def _refresh_output_info(self):

        dimensions = self._get_output_dimensions()

        if dimensions is None:

            self.output_info_var.set(
                "Seleccione un video."
            )

            return

        width, height, out_w, out_h = dimensions

        count = (
            self.end_frame
            - self.start_frame
            + 1
        )

        duration = count / self.fps

        reduction = 100 * (
            1 - (out_w * out_h)
            / (width * height)
        )

        if (width, height) == (out_w, out_h):

            scaling = "Sin escalamiento"

        else:

            scaling = "Reduccion proporcional"

        self.output_info_var.set(
            f"Entrada: {width} x {height} px\n"
            f"Salida: {out_w} x {out_h} px\n"
            f"{scaling}\n"
            f"Reduccion pixeles: {reduction:.2f}%\n"
            f"Frames: {count}\n"
            f"FPS: {self.fps:.3f}\n"
            f"Duracion: {duration:.3f} s\n"
            f"Formato: AVI/MJPEG\n"
            f"Relleno: ninguno"
        )


    def _build_roi_toolbar(self):

        toolbar = ctk.CTkFrame(
            self.tools_panel
        )

        toolbar.grid(
            row=0,
            column=0,
            padx=4,
            pady=(4, 8),
            sticky="ew"
        )

        toolbar.grid_columnconfigure(
            0, weight=1
        )

        ctk.CTkLabel(
            toolbar,
            text="01 - RECORTE ROI",
            font=ctk.CTkFont(
                size=13,
                weight="bold"
            )
        ).grid(
            row=0,
            column=0,
            padx=8,
            pady=(10, 6)
        )

        self.roi_select_button = ctk.CTkButton(
            toolbar,
            text="Seleccionar ROI",
            command=self._select_roi,
            state="disabled"
        )

        self.roi_select_button.grid(
            row=1,
            column=0,
            padx=8,
            pady=4,
            sticky="ew"
        )

        self.roi_reset_button = ctk.CTkButton(
            toolbar,
            text="Restablecer ROI",
            command=self._reset_roi,
            state="disabled"
        )

        self.roi_reset_button.grid(
            row=2,
            column=0,
            padx=8,
            pady=4,
            sticky="ew"
        )

        ctk.CTkLabel(
            toolbar,
            textvariable=self.roi_var,
            wraplength=190,
            justify="center"
        ).grid(
            row=3,
            column=0,
            padx=8,
            pady=(5, 10)
        )


    def _remap_masks(self, old_roi, new_roi):

        editor = self.mask_editor

        editor._cancel_drag()

        source_h, source_w = (
            self.frame_bgr.shape[:2]
        )

        old_x, old_y, _, _ = (
            old_roi
            if old_roi is not None
            else (0, 0, source_w, source_h)
        )

        new_x, new_y, new_w, new_h = (
            new_roi
            if new_roi is not None
            else (0, 0, source_w, source_h)
        )

        converted = []

        for x, y, w, h in editor.masks:

            # Coordenadas del video original.

            original_x = x + old_x
            original_y = y + old_y

            # Interseccion con el nuevo ROI.

            left = max(
                original_x, new_x
            )

            top = max(
                original_y, new_y
            )

            right = min(
                original_x + w,
                new_x + new_w
            )

            bottom = min(
                original_y + h,
                new_y + new_h
            )

            if right > left and bottom > top:

                converted.append((
                    left - new_x,
                    top - new_y,
                    right - left,
                    bottom - top
                ))

        editor.masks[:] = converted

        editor.selected = None
        editor.drag = None
        editor.draft = None
        editor.mode = "select"
        editor.preview = False

        editor.buttons["preview"].configure(
            text="Vista previa"
        )

        editor.canvas.configure(
            cursor="arrow"
        )

        editor._refresh_count()


    def get_original_masks(self):

        offset_x = 0
        offset_y = 0

        if self.crop_roi is not None:

            offset_x, offset_y, _, _ = (
                self.crop_roi
            )

        return [
            (
                x + offset_x,
                y + offset_y,
                w,
                h
            )
            for x, y, w, h
            in self.mask_editor.get_masks()
        ]


    def get_roi_masks(self):

        return self.mask_editor.get_masks()


    def _select_roi(self):

        if self.frame_bgr is None:
            return

        self._pause()

        try:

            roi = select_square_roi(
                self.frame_bgr.copy()
            )

            if roi is None:
                return

            x, y, w, h = map(int, roi)

            source_h, source_w = (
                self.frame_bgr.shape[:2]
            )

            if not (
                x >= 0
                and y >= 0
                and w > 0
                and h > 0
                and x + w <= source_w
                and y + h <= source_h
            ):
                raise ValueError(
                    "ROI fuera de los limites."
                )

            new_roi = (x, y, w, h)

            self._remap_masks(
                self.crop_roi,
                new_roi
            )

            self.crop_roi = new_roi

            self._refresh_output_info()

            self.roi_var.set(
                f"ROI: {w} x {h} px"
                f" | X:{x} Y:{y}"
            )

            for button in (
                self.mask_editor.buttons.values()
            ):
                button.configure(state="normal")

            self.canvas.configure(cursor="arrow")

            self.roi_reset_button.configure(
                state="normal"
            )

            self._render_preview()

            self.status_var.set(
                f"ROI aplicado: {w} x {h} px."
            )

        except Exception as exc:

            messagebox.showerror(
                "Error ROI",
                str(exc),
                parent=self
            )


    def _reset_roi(self):

        self._pause()

        if self.frame_bgr is None:
            return

        self._remap_masks(
            self.crop_roi,
            None
        )

        self.crop_roi = None

        self._refresh_output_info()

        self.roi_var.set(
            "ROI: imagen original"
        )

        self.roi_reset_button.configure(
            state="disabled"
        )

        for button in (
            self.mask_editor.buttons.values()
        ):
            button.configure(state="normal")

        self._render_preview()

        self.status_var.set(
            "Dimensiones originales recuperadas."
        )


    def _render_preview(self):

        if self.frame_bgr is None:
            return

        canvas_w = self.canvas.winfo_width()
        canvas_h = self.canvas.winfo_height()

        if canvas_w < 2 or canvas_h < 2:
            return

        frame = self.frame_bgr

        if self.crop_roi is not None:

            x, y, w, h = self.crop_roi

            frame = frame[y:y+h, x:x+w]

        height, width = frame.shape[:2]

        # Respect the sample aspect ratio of the source.

        display_width = width * self._get_sar()

        scale = min(
            canvas_w / display_width,
            canvas_h / height
        )

        preview_w = max(1, round(display_width * scale))
        preview_h = max(1, round(height * scale))

        rgb = cv2.cvtColor(
            frame,
            cv2.COLOR_BGR2RGB
        )

        image = Image.fromarray(rgb)

        image = image.resize(
            (preview_w, preview_h),
            Image.Resampling.BILINEAR
        )

        self.preview_image = ImageTk.PhotoImage(
            image,
            master=self.canvas
        )

        self.canvas.delete("all")

        self.canvas.create_image(
            canvas_w // 2,
            canvas_h // 2,
            image=self.preview_image,
            anchor="center"
        )

        self.mask_editor.set_transform(
            left=canvas_w // 2 - preview_w // 2,
            top=canvas_h // 2 - preview_h // 2,
            preview_w=preview_w,
            preview_h=preview_h,
            source_w=width,
            source_h=height,
        )

        self.mask_editor.draw()

    def _schedule_resize(self, event=None):

        if self.resize_job is not None:
            self.after_cancel(self.resize_job)

        self.resize_job = self.after(
            60, self._resize_preview
        )

    def _resize_preview(self):

        self.resize_job = None
        self._render_preview()

    def _show_frame(self, index):

        if self.cap is None:
            return False

        index = max(
            0, min(int(index), self.total_frames - 1)
        )

        if index == self.current_frame:
            return True

        # Sequential reading when possible.

        if index != self.current_frame + 1:

            if not self.cap.set(
                cv2.CAP_PROP_POS_FRAMES, index
            ):
                self.status_var.set(
                    f"No se pudo posicionar el frame {index}."
                )
                return False

        ok, frame = self.cap.read()

        if not ok or frame is None:

            self.status_var.set(
                f"No se pudo leer el frame {index}."
            )

            # Restore decoder position for the current frame.
            self.cap.set(
                cv2.CAP_PROP_POS_FRAMES,
                self.current_frame + 1
            )

            return False

        self.current_frame = index
        self.frame_bgr = frame

        self._refresh_frame_controls()
        self._render_preview()

        return True

    def _refresh_frame_controls(self):

        self.slider_updating = True

        try:
            self.slider.set(self.current_frame)
        finally:
            self.slider_updating = False

        self.frame_var.set(
            f"Frame: {self.current_frame}"
            f" / {self.total_frames - 1}"
        )

    def _slider_changed(self, value):

        if self.slider_updating:
            return

        self._pause()
        self._show_frame(round(value))

    def _go_to_frame(self, index):

        self._pause()
        self._show_frame(index)

    def _go_to_last(self):

        if self.total_frames:
            self._go_to_frame(self.total_frames - 1)

    def _step(self, delta):

        self._go_to_frame(
            self.current_frame + delta
        )

    def _toggle_playback(self):

        if self.playing:
            self._pause()
        else:
            self._play()

    def _play(self):

        if self.cap is None:
            return

        if not (
            self.start_frame <= self.current_frame
            < self.end_frame
        ):
            if not self._show_frame(self.start_frame):
                return

        self.playing = True

        self.play_button.configure(text="Pausar")

        self._schedule_playback()

    def _schedule_playback(self):

        if not self.playing:
            return

        delay = max(1, round(1000 / self.fps))

        self.play_job = self.after(
            delay, self._playback_tick
        )

    def _playback_tick(self):

        self.play_job = None

        if not self.playing:
            return

        if self.current_frame >= self.end_frame:

            self._pause()
            return

        if not self._show_frame(
            self.current_frame + 1
        ):

            self._pause()
            return

        self._schedule_playback()

    def _pause(self):

        self.playing = False

        if self.play_job is not None:

            self.after_cancel(self.play_job)
            self.play_job = None

        self.play_button.configure(text="Reproducir")

    def _mark_start(self):

        if self.cap is None:
            return

        self._pause()

        self.start_frame = self.current_frame

        if self.end_frame < self.start_frame:
            self.end_frame = self.start_frame

        self._refresh_range()

    def _mark_end(self):

        if self.cap is None:
            return

        self._pause()

        self.end_frame = self.current_frame

        if self.start_frame > self.end_frame:
            self.start_frame = self.end_frame

        self._refresh_range()

    def _apply_entries(self, event=None):

        if self.cap is None:
            return

        self._pause()

        try:

            start = int(self.start_var.get())
            end = int(self.end_var.get())

            if not (
                0 <= start <= end < self.total_frames
            ):
                raise ValueError(
                    "Rango de frames no valido."
                )

            self.start_frame = start
            self.end_frame = end

        except ValueError as exc:

            messagebox.showwarning(
                "Rango incorrecto",
                str(exc),
                parent=self
            )

        self._refresh_range()

    def _reset_range(self):

        if self.cap is None:
            return

        self._pause()

        self.start_frame = 0
        self.end_frame = self.total_frames - 1

        self._refresh_range()

    def _refresh_range(self):

        self.start_var.set(str(self.start_frame))
        self.end_var.set(str(self.end_frame))

        count = self.end_frame - self.start_frame + 1

        duration = count / self.fps

        self.range_var.set(
            f"Frames seleccionados: {count}"
            f" | Duracion equivalente: {duration:.3f} s"
        )

        self._refresh_output_info()

    def _close(self):

        if self.exporting:

            messagebox.showwarning(
                "Exportacion en curso",
                "Espere hasta finalizar la exportacion.",
                parent=self.export_window or self
            )

            return

        self._pause()

        if self.resize_job is not None:
            self.after_cancel(self.resize_job)

        if self.cap is not None:
            self.cap.release()

        self.destroy()


def main():

    ctk.set_appearance_mode("dark")
    ctk.set_default_color_theme("blue")

    app = SpatialSweepEditor()

    if len(sys.argv) > 1:

        path = sys.argv[1]

        app.after(
            150,
            lambda: app._load_video(path)
        )

    app.mainloop()


if __name__ == "__main__":

    main()
