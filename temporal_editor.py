import math
import os
import time

import cv2
import customtkinter as ctk
from PIL import Image
from tkinter import messagebox, Canvas


class TemporalEditor(ctk.CTkToplevel):
    """Frame-accurate temporal selection for conventional videos."""

    def __init__(self, parent, video_path, initial_range=None,
                 initial_mode="Directa"):
        super().__init__(parent)

        self.withdraw()
        self.title("Cube Simulator - Editor temporal")
        self.geometry("1000x650")
        self.minsize(780, 540)
        self.resizable(True, True)

        self.video_path = video_path
        self.initial_mode = initial_mode
        self.result = None
        self.frames = []
        self.current = 0
        self.start_frame = 0
        self.end_frame = 0
        self.preview_image = None

        self.playing = False
        self.playback_job = None
        self.playback_deadline = 0.0
        self.pingpong_position = None

        try:
            self._load_video()

            self.end_frame = self.total_frames - 1

            if initial_range is not None:
                first, last = initial_range
                if 0 <= first <= last < self.total_frames:
                    self.start_frame = first
                    self.end_frame = last
                    self.current = first

            self._build_interface()
            first, _, _ = self._playback_bounds()
            self._show_frame(first)

            self.protocol("WM_DELETE_WINDOW", self._cancel)
            self.bind("<Left>", lambda e: self._step(-1))
            self.bind("<Right>", lambda e: self._step(1))
            self.bind("<Home>", lambda e: self._show_frame(0))
            self.bind(
                "<End>",
                lambda e: self._show_frame(self.total_frames - 1)
            )
            self.bind("<Escape>", lambda e: self._cancel())

            self.deiconify()
            self.grab_set()
            self.focus_set()

        except Exception:
            self.destroy()
            raise

    def _load_video(self):

        if os.path.splitext(self.video_path)[1].lower() == ".dcm":
            raise ValueError(
                "El editor temporal DICOM aun no esta habilitado."
            )

        cap = cv2.VideoCapture(self.video_path)

        try:
            if not cap.isOpened():
                raise RuntimeError("No se pudo abrir el video.")

            self.fps = float(cap.get(cv2.CAP_PROP_FPS))

            if not math.isfinite(self.fps) or self.fps <= 0:
                raise RuntimeError("FPS de origen no validos.")

            reported = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))

            while True:
                ok, frame = cap.read()

                if not ok:
                    break

                h, w = frame.shape[:2]

                if not self.frames:
                    self.width = w
                    self.height = h

                scale = min(900 / w, 900 / h, 1.0)

                pw = max(1, round(w * scale))
                ph = max(1, round(h * scale))

                if (pw, ph) != (w, h):
                    frame = cv2.resize(
                        frame,
                        (pw, ph),
                        interpolation=cv2.INTER_AREA
                    )

                gray = cv2.cvtColor(
                    frame, cv2.COLOR_BGR2GRAY
                )

                self.frames.append(gray)

        finally:
            cap.release()

        self.total_frames = len(self.frames)

        if self.total_frames < 2:
            raise RuntimeError(
                "El video debe contener al menos dos fotogramas."
            )

        if reported > 0 and reported != self.total_frames:
            raise RuntimeError(
                f"Frames declarados: {reported}. "
                f"Frames decodificados: {self.total_frames}. "
                "Revise el archivo antes de editarlo."
            )

    def _build_interface(self):

        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=1)

        header = ctk.CTkFrame(self, fg_color="transparent")
        header.grid(
            row=0, column=0, sticky="ew",
            padx=12, pady=(8, 4)
        )

        ctk.CTkLabel(
            header,
            text="EDITOR TEMPORAL",
            font=("Roboto", 22, "bold")
        ).pack()

        ctk.CTkLabel(
            header,
            text=os.path.basename(self.video_path)
        ).pack()

        ctk.CTkLabel(
            header,
            text=(
                f"Resolucion: {self.width} x {self.height} | "
                f"FPS: {self.fps:.3f} | "
                f"Frames: {self.total_frames}"
            )
        ).pack()

        body = ctk.CTkFrame(
            self, fg_color="transparent"
        )

        body.grid(
            row=1, column=0,
            sticky="nsew", padx=12, pady=4
        )

        body.grid_columnconfigure(0, weight=1)
        body.grid_columnconfigure(1, weight=0)
        body.grid_rowconfigure(0, weight=1)

        # Adaptive ultrasound viewer.

        viewer = ctk.CTkFrame(body)

        viewer.grid(
            row=0, column=0,
            sticky="nsew", padx=(0, 8)
        )

        viewer.grid_columnconfigure(0, weight=1)
        viewer.grid_rowconfigure(0, weight=1)

        self.image_area = ctk.CTkFrame(
            viewer, fg_color="#080808"
        )

        self.image_area.grid(
            row=0, column=0,
            sticky="nsew", padx=5, pady=5
        )

        self.image_label = ctk.CTkLabel(
            self.image_area, text="",
            width=1, height=1
        )

        self.image_label.place(
            relx=0.5, rely=0.5,
            anchor="center"
        )

        self.frame_label = ctk.CTkLabel(
            viewer,
            text="",
            font=("Roboto", 14, "bold")
        )

        self.frame_label.grid(
            row=1, column=0, pady=4
        )

        # Right-hand selection panel.

        selection = ctk.CTkScrollableFrame(
            body, width=285
        )

        selection.grid(
            row=0, column=1, sticky="nsew"
        )

        selection.grid_columnconfigure(0, weight=1)
        selection.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(
            selection,
            text="SEGMENTO TEMPORAL",
            font=("Roboto", 16, "bold")
        ).grid(
            row=0, column=0, columnspan=2,
            pady=(6, 8)
        )

        self.start_var = ctk.StringVar(
            value=str(self.start_frame)
        )

        self.end_var = ctk.StringVar(
            value=str(self.end_frame)
        )

        ctk.CTkLabel(
            selection, text="Frame inicial"
        ).grid(
            row=1, column=0, columnspan=2,
            sticky="w", padx=6
        )

        ctk.CTkEntry(
            selection,
            textvariable=self.start_var,
            width=90
        ).grid(
            row=2, column=0,
            sticky="ew", padx=5, pady=3
        )

        ctk.CTkButton(
            selection,
            text="Ir a inicio",
            width=100,
            command=lambda: self._go_to_entry(
                self.start_var
            )
        ).grid(
            row=2, column=1,
            sticky="ew", padx=5, pady=3
        )

        ctk.CTkButton(
            selection,
            text="Marcar inicio",
            command=self._mark_start
        ).grid(
            row=3, column=0, columnspan=2,
            sticky="ew", padx=5, pady=3
        )

        ctk.CTkLabel(
            selection, text="Frame final"
        ).grid(
            row=4, column=0, columnspan=2,
            sticky="w", padx=6, pady=(6, 0)
        )

        ctk.CTkEntry(
            selection,
            textvariable=self.end_var,
            width=90
        ).grid(
            row=5, column=0,
            sticky="ew", padx=5, pady=3
        )

        ctk.CTkButton(
            selection,
            text="Ir a final",
            width=100,
            command=lambda: self._go_to_entry(
                self.end_var
            )
        ).grid(
            row=5, column=1,
            sticky="ew", padx=5, pady=3
        )

        ctk.CTkButton(
            selection,
            text="Marcar final",
            command=self._mark_end
        ).grid(
            row=6, column=0, columnspan=2,
            sticky="ew", padx=5, pady=3
        )

        ctk.CTkButton(
            selection,
            text="Actualizar rango",
            command=self._update_range
        ).grid(
            row=7, column=0, columnspan=2,
            sticky="ew", padx=5, pady=(8, 3)
        )

        self.summary_label = ctk.CTkLabel(
            selection,
            text="",
            justify="left",
            font=("Roboto", 14, "bold")
        )

        self.summary_label.grid(
            row=8, column=0, columnspan=2,
            sticky="w", padx=8, pady=8
        )

        ctk.CTkButton(
            selection,
            text="Restablecer",
            fg_color="#555555",
            command=self._reset_range
        ).grid(
            row=9, column=0, columnspan=2,
            sticky="ew", padx=5, pady=3
        )

        # Fixed action buttons, outside scrolling panel.

        actions = ctk.CTkFrame(body)

        actions.grid(
            row=1, column=1,
            sticky="ew", pady=(5, 0)
        )

        actions.grid_columnconfigure(0, weight=1)

        ctk.CTkButton(
            actions,
            text="Aplicar segmento",
            fg_color="#2F7D4A",
            command=self._apply
        ).grid(
            row=0, column=0,
            sticky="ew", padx=6, pady=4
        )

        ctk.CTkButton(
            actions,
            text="Cancelar",
            fg_color="#555555",
            command=self._cancel
        ).grid(
            row=1, column=0,
            sticky="ew", padx=6, pady=4
        )

        # Bottom timeline and navigation.

        timeline = ctk.CTkFrame(self)

        timeline.grid(
            row=2, column=0,
            sticky="ew", padx=12, pady=(4, 8)
        )

        self.range_canvas = Canvas(
            timeline,
            height=30,
            background="#242424",
            highlightthickness=0
        )

        self.range_canvas.pack(
            fill="x", padx=14, pady=(4, 0)
        )

        self.range_canvas.bind(
            "<Configure>",
            lambda event: self._draw_range()
        )

        self.slider = ctk.CTkSlider(
            timeline,
            from_=0,
            to=self.total_frames - 1,
            number_of_steps=self.total_frames - 1,
            command=self._show_frame
        )

        self.slider.pack(
            fill="x", padx=14, pady=3
        )

        navigation = ctk.CTkFrame(
            timeline, fg_color="transparent"
        )

        navigation.pack(pady=4)

        controls = [
            ("Inicio", lambda: self._show_frame(0)),
            ("-10", lambda: self._step(-10)),
            ("-1", lambda: self._step(-1)),
            ("+1", lambda: self._step(1)),
            ("+10", lambda: self._step(10)),
            ("Final", lambda: self._show_frame(
                self.total_frames - 1
            ))
        ]

        for label, command in controls:
            ctk.CTkButton(
                navigation,
                text=label,
                width=85,
                command=command
            ).pack(
                side="left", padx=3, pady=3
            )

        playback = ctk.CTkFrame(
            timeline, fg_color="transparent"
        )

        playback.pack(pady=(0, 4))

        self.loop_var = ctk.BooleanVar(value=True)

        self.btn_play = ctk.CTkButton(
            playback,
            text="Reproducir",
            width=110,
            fg_color="#2F7D4A",
            command=self._play
        )

        self.btn_play.pack(
            side="left", padx=4, pady=3
        )

        self.btn_pause = ctk.CTkButton(
            playback,
            text="Pausar",
            width=90,
            command=self._pause,
            state="disabled"
        )

        self.btn_pause.pack(
            side="left", padx=4, pady=3
        )

        ctk.CTkButton(
            playback,
            text="Detener",
            width=90,
            fg_color="#555555",
            command=self._stop
        ).pack(
            side="left", padx=4, pady=3
        )

        ctk.CTkCheckBox(
            playback,
            text="Bucle",
            variable=self.loop_var,
            width=75
        ).pack(
            side="left", padx=8, pady=3
        )

        mode_controls = ctk.CTkFrame(
            timeline, fg_color="transparent"
        )

        mode_controls.pack(pady=(0, 4))

        ctk.CTkLabel(
            mode_controls,
            text="Modo de reproduccion:"
        ).pack(side="left", padx=6)

        self.playback_mode_var = ctk.StringVar(
            value=self.initial_mode
        )

        self.playback_mode_selector = ctk.CTkSegmentedButton(
            mode_controls,
            values=["Directa", "Inversa", "Ping-Pong"],
            variable=self.playback_mode_var,
            command=self._on_playback_mode_change
        )

        self.playback_mode_selector.pack(
            side="left", padx=6
        )

        self.playback_status = ctk.CTkLabel(
            timeline,
            text="Reproduccion detenida",
            text_color="gray",
            font=("Roboto", 12)
        )

        self.playback_status.pack(pady=(0, 4))

        self.image_area.bind(
            "<Configure>",
            lambda event: self._render_preview()
        )

        self._refresh_summary()

    def _render_preview(self):

        if not self.frames:
            return

        available_w = self.image_area.winfo_width() - 12
        available_h = self.image_area.winfo_height() - 12

        if available_w < 20 or available_h < 20:
            return

        image = Image.fromarray(
            self.frames[self.current]
        )

        w, h = image.size

        scaling = self.image_label._get_widget_scaling()

        scale = min(
            available_w / (w * scaling),
            available_h / (h * scaling)
        )

        display_size = (
            max(1, int(w * scale)),
            max(1, int(h * scale))
        )

        self.preview_image = ctk.CTkImage(
            light_image=image,
            dark_image=image,
            size=display_size
        )

        self.image_label.configure(
            image=self.preview_image
        )

    def _draw_range(self):

        canvas = self.range_canvas
        canvas.delete("all")

        width = canvas.winfo_width()

        if width < 30:
            return

        left = 10
        right = width - 10
        span = right - left
        total = self.total_frames - 1

        x_start = left + span * self.start_frame / total
        x_end = left + span * self.end_frame / total
        x_current = left + span * self.current / total

        canvas.create_rectangle(
            left, 16, right, 24,
            fill="#555555", outline=""
        )

        canvas.create_rectangle(
            x_start, 16, x_end, 24,
            fill="#2F9D68", outline=""
        )

        canvas.create_line(
            x_start, 13, x_start, 27,
            fill="#79D7A3", width=2
        )

        canvas.create_line(
            x_end, 13, x_end, 27,
            fill="#79D7A3", width=2
        )

        canvas.create_line(
            x_current, 12, x_current, 28,
            fill="#42A5F5", width=2
        )

        canvas.create_text(
            width / 2, 7,
            text=(
                f"F{self.start_frame} - "
                f"F{self.end_frame}"
            ),
            fill="#DDDDDD",
            font=("Arial", 9)
        )

    def _go_to_entry(self, variable):

        try:
            index = int(variable.get())

            if not 0 <= index < self.total_frames:
                raise ValueError

        except ValueError:
            messagebox.showwarning(
                "Frame no valido",
                "Introduzca un indice dentro del video.",
                parent=self
            )
            return

        self._show_frame(index)

    def _show_frame(self, index, *, playback=False):

        if not playback:
            self._pause()
            self.pingpong_position = None

        index = max(
            0,
            min(self.total_frames - 1, int(round(index)))
        )

        self.current = index

        self._render_preview()

        self.slider.set(index)

        self.frame_label.configure(
            text=(
                f"Frame {index} / {self.total_frames - 1}"
                f" | Tiempo nominal: {index / self.fps:.3f} s"
            )
        )

        self._draw_range()

    def _pingpong_length(self):

        return 2 * (self.end_frame - self.start_frame)

    def _pingpong_frame(self, position):

        distance = self.end_frame - self.start_frame

        if position <= distance:
            return self.start_frame + position

        return self.start_frame + 2 * distance - position

    def _playback_bounds(self):

        if self.playback_mode_var.get() == "Inversa":
            return self.end_frame, self.start_frame, -1

        return self.start_frame, self.end_frame, 1

    def _on_playback_mode_change(self, mode):

        self._pause()

        first, _, _ = self._playback_bounds()

        self._show_frame(first)
        self._refresh_summary()

        self.playback_status.configure(
            text=f"Modo {mode.lower()} | Reproduccion detenida",
            text_color="gray"
        )

    def _play(self):

        if self.playing:
            return

        if not self._update_range():
            return

        first, last, direction = self._playback_bounds()

        if self.playback_mode_var.get() == "Ping-Pong":

            if self.pingpong_position is None:
                self.pingpong_position = 0

            self._show_frame(
                self._pingpong_frame(
                    self.pingpong_position
                ),
                playback=True
            )

        elif (
            not self.start_frame <= self.current <= self.end_frame
            or self.current == last
        ):
            self._show_frame(
                first,
                playback=True
            )

        self.playing = True

        self.btn_play.configure(state="disabled")
        self.btn_pause.configure(state="normal")

        self.playback_status.configure(
            text=(
                f"Reproduccion {self.playback_mode_var.get().lower()}"
                f" | {self.fps:.3f} FPS nominales"
            ),
            text_color="#79D7A3"
        )

        self.playback_deadline = (
            time.perf_counter() + 1.0 / self.fps
        )

        self._schedule_playback()

    def _schedule_playback(self):

        if not self.playing:
            return

        remaining = (
            self.playback_deadline - time.perf_counter()
        )

        delay_ms = max(
            1, math.ceil(remaining * 1000)
        )

        self.playback_job = self.after(
            delay_ms,
            self._playback_tick
        )

    def _playback_tick(self):

        self.playback_job = None

        if not self.playing:
            return

        try:

            if self.playback_mode_var.get() == "Ping-Pong":

                next_position = self.pingpong_position + 1

                if next_position >= self._pingpong_length():

                    if self.loop_var.get():
                        next_position = 0

                    else:
                        self._pause()
                        self.pingpong_position = None

                        self.playback_status.configure(
                            text="Fin del ciclo Ping-Pong",
                            text_color="gray"
                        )

                        return

                self.pingpong_position = next_position

                next_frame = self._pingpong_frame(
                    next_position
                )

            else:

                first, last, direction = self._playback_bounds()

                next_frame = self.current + direction

                if not self.start_frame <= next_frame <= self.end_frame:

                    if self.loop_var.get():
                        next_frame = first

                    else:
                        self._pause()

                        self.playback_status.configure(
                            text="Fin del segmento",
                            text_color="gray"
                        )

                        return

            self._show_frame(
                next_frame,
                playback=True
            )

            self.playback_deadline += 1.0 / self.fps

            # Avoid bursts when rendering cannot keep up.
            now = time.perf_counter()

            if self.playback_deadline <= now:
                self.playback_deadline = (
                    now + 1.0 / self.fps
                )

            self._schedule_playback()

        except Exception as exc:

            self._pause()

            messagebox.showerror(
                "Error de reproduccion",
                str(exc),
                parent=self
            )

    def _pause(self):

        was_playing = self.playing

        self.playing = False

        if self.playback_job is not None:

            self.after_cancel(self.playback_job)
            self.playback_job = None

        if hasattr(self, "btn_play"):
            self.btn_play.configure(state="normal")

        if hasattr(self, "btn_pause"):
            self.btn_pause.configure(state="disabled")

        if was_playing and hasattr(self, "playback_status"):

            self.playback_status.configure(
                text="Reproduccion pausada",
                text_color="gray"
            )

    def _stop(self):

        self._pause()

        if not self._update_range():
            return

        first, _, _ = self._playback_bounds()

        self._show_frame(first)

        self.playback_status.configure(
            text="Reproduccion detenida",
            text_color="gray"
        )

    def _step(self, delta):
        self._show_frame(self.current + delta)

    def _mark_start(self):
        self.start_var.set(str(self.current))
        self._update_range()

    def _mark_end(self):
        self.end_var.set(str(self.current))
        self._update_range()

    def _update_range(self):

        self._pause()

        try:
            first = int(self.start_var.get())
            last = int(self.end_var.get())

            if not 0 <= first < last < self.total_frames:
                raise ValueError(
                    "Seleccione un rango valido "
                    "de al menos dos frames."
                )

        except ValueError as exc:
            messagebox.showwarning(
                "Rango temporal",
                str(exc),
                parent=self
            )
            return False

        if (
            first != self.start_frame
            or last != self.end_frame
        ):
            self.pingpong_position = None

        self.start_frame = first
        self.end_frame = last

        self._refresh_summary()
        return True

    def _refresh_summary(self):

        count = self.end_frame - self.start_frame + 1
        percentage = 100 * count / self.total_frames

        extra = ""

        if self.playback_mode_var.get() == "Ping-Pong":

            cycle_count = self._pingpong_length()

            extra = (
                f"\nPing-Pong: {cycle_count} frames"
                f"\nCiclo: {cycle_count / self.fps:.3f} s"
            )

        self.summary_label.configure(
            text=(
                f"Seleccion: F{self.start_frame}-F{self.end_frame}\n"
                f"Frames: {count} / {self.total_frames}\n"
                f"Duracion: {count / self.fps:.3f} s\n"
                f"Segmento: {percentage:.2f} %"
                f"{extra}"
            )
        )

        self._draw_range()

    def _reset_range(self):

        self.start_var.set("0")
        self.end_var.set(str(self.total_frames - 1))

        self._update_range()
        self._show_frame(0)

    def _apply(self):

        if not self._update_range():
            return

        self.result = (
            self.start_frame,
            self.end_frame,
            self.playback_mode_var.get()
        )

        self.destroy()

    def _cancel(self):
        self._pause()
        self.result = None
        self.destroy()


def select_temporal_range(parent, video_path, initial_range=None,
                          initial_mode="Directa"):

    editor = TemporalEditor(
        parent,
        video_path,
        initial_range,
        initial_mode
    )

    parent.wait_window(editor)

    return editor.result
