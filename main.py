import json
import os
import traceback
import sys
import subprocess
from pathlib import Path

import customtkinter as ctk
import cv2
import numpy as np
from tkinter import filedialog, messagebox

from cube_processing import (
    app_log_path,
    apply_anonymization,
    export_pseudo4d_clips,
    export_anonymized_avi,
    prepare_opus4d_intervals,
    get_logger,
    process_to_nrrd,
    read_middle_frame,
    to_uint8_for_display,
)

from temporal_editor import select_temporal_range
from roi_editor import select_square_roi

from native_dicom_processing import (
    is_dicom_source,
    probe_dicom,
    read_dicom_middle_frame,
    export_dicom_ffv1,
)
from native_video_processing import (
    probe_video,
    crop_native,
    scale_to_square,
)

ctk.set_appearance_mode("Dark")
ctk.set_default_color_theme("blue")

MODE_PSEUDO_3D = "Pseudo 3D"
MODE_PSEUDO_4D = "Pseudo 4D"
MODE_ANON_AVI = "Archivo anonimizado"
MODE_OPUS_4D = "OPUS 4D (test)"


def appdata_config_path():
    appdata = os.environ.get("APPDATA")
    cfg_dir = os.path.join(appdata, "Cube_Simulator")
    os.makedirs(cfg_dir, exist_ok=True)
    return os.path.join(cfg_dir, "config.json")


def load_config():
    cfg_path = appdata_config_path()
    if os.path.isfile(cfg_path):
        try:
            with open(cfg_path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}
    return {}


def save_config(cfg: dict):
    cfg_path = appdata_config_path()
    with open(cfg_path, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)


def default_workspace_dir():
    local = os.environ.get("LOCALAPPDATA")
    return os.path.join(local, "Cube_Simulator_Workspace")


def ensure_workspace_dirs(workspace_dir: str):
    data_dir = os.path.join(workspace_dir, "data_source")
    out_dir = os.path.join(workspace_dir, "output_volumes")
    presets = os.path.join(workspace_dir, "presets")
    os.makedirs(data_dir, exist_ok=True)
    os.makedirs(out_dir, exist_ok=True)
    os.makedirs(presets, exist_ok=True)
    return data_dir, out_dir, presets


class CubeSimulator(ctk.CTk):
    def __init__(self):
        super().__init__()
        self.logger = get_logger()
        self.cfg = load_config()

        if self.cfg.get("output_mode") == "AVI anonimizado":
            self.cfg["output_mode"] = MODE_ANON_AVI
        self.title("Cube Simulator - OPUS 4D / Spatial Sweep")
        self.geometry("900x800")

        self.spatial_sweep_process = None
        self.video_actual = None
        self.temporal_range = None
        self.temporal_mode = "Directa"
        self.crop_roi = None
        self.mask_rects = []
        self.mask_mode = self.cfg.get("mask_mode", "black")
        self.output_mode_var = ctk.StringVar(value=self.cfg.get("output_mode", MODE_PSEUDO_3D))
        self.p4d_motion_var = ctk.StringVar(value="Lineal")
        self.p4d_sweep_cm_var = ctk.StringVar(value=str(self.cfg.get("p4d_sweep_cm", "2.0")))
        self.p4d_z_slices_var = ctk.StringVar(value=str(self.cfg.get("p4d_z_slices", "40")))
        self.p4d_clip_duration_var = ctk.StringVar(value=str(self.cfg.get("p4d_clip_duration_s", "2.0")))
        self.p4d_clip_start_var = ctk.StringVar(value=str(self.cfg.get("p4d_clip_start_pct", "50")))

        self.opus_intervals_var = ctk.StringVar(value="32")
        self.opus_start_var = ctk.StringVar(value=str(self.cfg.get("opus_start_pct", "0")))
        self.opus_end_var = ctk.StringVar(value=str(self.cfg.get("opus_end_pct", "100")))
        self.opus_size_var = ctk.StringVar(value="original")

        saved_phase = self.cfg.get("opus_phase_distribution", "Nativa")
        if saved_phase not in ("Nativa", "Uniforme"):
            saved_phase = "Nativa"
        self.opus_phase_var = ctk.StringVar(value=saved_phase)

        self.label_titulo = ctk.CTkLabel(self, text="CUBE SIMULATOR", font=("Roboto", 28, "bold"))
        self.label_titulo.pack(pady=(18, 8))

        self.btn_spatial_sweep = ctk.CTkButton(
            self,
            text="ABRIR SPATIAL SWEEP EDITOR",
            command=self.abrir_spatial_sweep,
            fg_color="#226749",
            hover_color="#184F38",
            width=300,
            height=36,
            font=("Roboto", 14, "bold")
        )

        self.btn_spatial_sweep.pack(pady=(2, 8))

        self.mode_frame = ctk.CTkFrame(self)
        self.mode_frame.pack(padx=18, pady=6, fill="x")

        self.mode_title = ctk.CTkLabel(self.mode_frame, text="Modo de salida", font=("Roboto", 18, "bold"))
        self.mode_title.pack(anchor="w", padx=14, pady=(12, 4))

        self.mode_switch = ctk.CTkSegmentedButton(
            self.mode_frame,
            values=[MODE_PSEUDO_3D, MODE_PSEUDO_4D, MODE_ANON_AVI, MODE_OPUS_4D],
            variable=self.output_mode_var,
            command=self._on_mode_change,
        )
        self.mode_switch.pack(anchor="w", padx=14, pady=6)

        self.mode_hint = ctk.CTkLabel(self.mode_frame, text="", text_color="gray", justify="left")
        self.mode_hint.pack(anchor="w", padx=14, pady=(2, 12))

        self.opus_frame = ctk.CTkFrame(self.mode_frame)
        self.opus_frame.pack(fill="x", padx=12, pady=(0, 12))
        ctk.CTkLabel(self.opus_frame, text="Intervalos (2-32)").grid(row=0, column=0, padx=10, pady=8)
        ctk.CTkOptionMenu(self.opus_frame, width=70, variable=self.opus_intervals_var, values=[str(i) for i in range(2, 33)]).grid(row=0, column=1, padx=8, pady=8)
        ctk.CTkLabel(self.opus_frame, text="Inicio (%)").grid(row=0, column=2, padx=8)
        ctk.CTkEntry(self.opus_frame, width=70, textvariable=self.opus_start_var).grid(row=0, column=3, padx=8)
        ctk.CTkLabel(self.opus_frame, text="Fin (%)").grid(row=0, column=4, padx=8)
        ctk.CTkEntry(self.opus_frame, width=70, textvariable=self.opus_end_var).grid(row=0, column=5, padx=8)

        ctk.CTkLabel(self.opus_frame, text="Resolucion nativa").grid(row=1, column=0, columnspan=2, padx=10, pady=8, sticky="w")
        ctk.CTkLabel(self.opus_frame, text="Original", width=100).grid(row=1, column=2, columnspan=2, padx=8, pady=8)
        ctk.CTkLabel(self.opus_frame, text="Sin escalado ni relleno").grid(row=1, column=4, columnspan=2, padx=8, pady=8)

        ctk.CTkLabel(
            self.opus_frame,
            text="Distribucion de fases"
        ).grid(
            row=2, column=0, columnspan=2,
            padx=10, pady=8, sticky="w"
        )

        ctk.CTkOptionMenu(
            self.opus_frame,
            width=140,
            variable=self.opus_phase_var,
            values=["Nativa", "Uniforme"]
        ).grid(
            row=2, column=2, columnspan=2,
            padx=8, pady=8
        )

        self.p4d_frame = ctk.CTkFrame(self.mode_frame)
        self.p4d_frame.pack(fill="x", padx=12, pady=(0, 12))

        self.p4d_title = ctk.CTkLabel(self.p4d_frame, text="Parametros de Pseudo 4D", font=("Roboto", 16, "bold"))
        self.p4d_title.grid(row=0, column=0, columnspan=4, sticky="w", padx=12, pady=(10, 6))

        self.p4d_motion_label = ctk.CTkLabel(self.p4d_frame, text="Movimiento sintetico")
        self.p4d_motion_label.grid(row=1, column=0, sticky="w", padx=12, pady=6)
        self.p4d_motion = ctk.CTkLabel(self.p4d_frame, text="Lineal", text_color="white")
        self.p4d_motion.grid(row=1, column=1, columnspan=3, sticky="w", padx=12, pady=6)

        self.p4d_sweep_label = ctk.CTkLabel(self.p4d_frame, text="Barrido simulado (cm)")
        self.p4d_sweep_label.grid(row=2, column=0, sticky="w", padx=12, pady=6)
        self.p4d_sweep_entry = ctk.CTkEntry(self.p4d_frame, textvariable=self.p4d_sweep_cm_var, width=120)
        self.p4d_sweep_entry.grid(row=2, column=1, sticky="w", padx=12, pady=6)

        self.p4d_z_label = ctk.CTkLabel(self.p4d_frame, text="Posiciones en Z")
        self.p4d_z_label.grid(row=2, column=2, sticky="w", padx=12, pady=6)
        self.p4d_z_entry = ctk.CTkEntry(self.p4d_frame, textvariable=self.p4d_z_slices_var, width=120)
        self.p4d_z_entry.grid(row=2, column=3, sticky="w", padx=12, pady=6)

        self.p4d_clip_label = ctk.CTkLabel(self.p4d_frame, text="Duracion microclip (s)")
        self.p4d_clip_label.grid(row=3, column=0, sticky="w", padx=12, pady=6)
        self.p4d_clip_entry = ctk.CTkEntry(self.p4d_frame, textvariable=self.p4d_clip_duration_var, width=120)
        self.p4d_clip_entry.grid(row=3, column=1, sticky="w", padx=12, pady=6)

        self.p4d_start_label = ctk.CTkLabel(self.p4d_frame, text="Inicio microclip (%)")
        self.p4d_start_label.grid(row=3, column=2, sticky="w", padx=12, pady=6)
        self.p4d_start_entry = ctk.CTkEntry(self.p4d_frame, textvariable=self.p4d_clip_start_var, width=120)
        self.p4d_start_entry.grid(row=3, column=3, sticky="w", padx=12, pady=6)

        self.p4d_note = ctk.CTkLabel(
            self.p4d_frame,
            text="Paso actual: Pseudo 4D conserva el movimiento temporal del video base y crea clips por posicion Z con desplazamiento lineal.",
            text_color="gray",
            justify="left",
            wraplength=760,
        )
        self.p4d_note.grid(row=4, column=0, columnspan=4, sticky="w", padx=12, pady=(4, 12))

        self.status_label = ctk.CTkLabel(self, text="Inicializando...", text_color="gray")
        self.status_label.pack(pady=4)

        self.workspace_frame = ctk.CTkFrame(self)
        self.workspace_frame.pack(padx=18, pady=6, fill="x")
        self.btn_change_workspace = ctk.CTkButton(self.workspace_frame, text="Cambiar workspace", command=self.cambiar_workspace, fg_color="#3F6AA2")
        self.btn_change_workspace.pack(side="left", padx=8, pady=10)
        self.btn_open_output = ctk.CTkButton(self.workspace_frame, text="Abrir carpeta de salida", command=self.abrir_carpeta_salida, fg_color="#2F7D4A")
        self.btn_open_output.pack(side="left", padx=8, pady=10)
        self.btn_preview_p4d = ctk.CTkButton(self.workspace_frame, text="Ver dataset Pseudo 4D", command=self.previsualizar_dataset_pseudo4d, fg_color="#7A5C1E")
        self.btn_preview_p4d.pack(side="left", padx=8, pady=10)

        self.btn_cargar = ctk.CTkButton(self, text="1. CARGAR MP4 / AVI / DICOM", command=self.seleccionar_archivo)
        self.btn_cargar.pack(pady=6)

        self.temporal_frame = ctk.CTkFrame(self)
        self.temporal_frame.pack(
            fill="x", padx=18, pady=4
        )

        self.btn_temporal = ctk.CTkButton(
            self.temporal_frame,
            text="2. EDITOR TEMPORAL",
            command=self.abrir_editor_temporal,
            state="disabled"
        )

        self.btn_temporal.pack(
            side="left", padx=8, pady=6
        )

        self.btn_temporal_reset = ctk.CTkButton(
            self.temporal_frame,
            text="Restablecer tiempo",
            command=self.reset_temporal,
            state="disabled",
            fg_color="#555555"
        )

        self.btn_temporal_reset.pack(
            side="left", padx=8, pady=6
        )

        self.temporal_label = ctk.CTkLabel(
            self.temporal_frame,
            text="Rango porcentual",
            text_color="gray"
        )

        self.temporal_label.pack(
            side="left", padx=8, pady=6
        )

        self.frame_tools = ctk.CTkFrame(self)
        self.frame_tools.pack(pady=6, fill="x", padx=18)

        self.btn_roi = ctk.CTkButton(self.frame_tools, text="3. DEFINIR RECORTE (ROI)", command=self.definir_roi, state="disabled")
        self.btn_roi.pack(side="left", padx=8, pady=10)

        self.btn_masks = ctk.CTkButton(self.frame_tools, text="4. DEFINIR MASCARAS", command=self.definir_mascaras, state="disabled")
        self.btn_masks.pack(side="left", padx=8, pady=10)

        self.mask_mode_var = ctk.StringVar(value=self.mask_mode)
        self.opt_black = ctk.CTkRadioButton(
            self.frame_tools,
            text="Tapar (negro)",
            variable=self.mask_mode_var,
            value="black",
            command=self._update_mask_mode,
            state="disabled",
        )
        self.opt_black.pack(side="left", padx=10)

        self.opt_blur = ctk.CTkRadioButton(
            self.frame_tools,
            text="Difuminar",
            variable=self.mask_mode_var,
            value="blur",
            command=self._update_mask_mode,
            state="disabled",
        )
        self.opt_blur.pack(side="left", padx=10)

        self.btn_previa = ctk.CTkButton(self, text="5. PREVISUALIZAR RESULTADO", command=self.preview_resultado, state="disabled")
        self.btn_previa.pack(pady=10)

        self.btn_procesar = ctk.CTkButton(self, text="6. GENERAR PSEUDO 3D (.NRRD)", command=self.iniciar_proceso, state="disabled", fg_color="green")
        self.btn_procesar.pack(pady=10)

        self.btn_scale511 = ctk.CTkButton(
            self,
            text="7. ESCALAR ARCHIVO A 511 x 511 PX",
            command=self.escalar_archivo_511,
            fg_color="#226749"
        )

        self.btn_reset = ctk.CTkButton(self, text="Reiniciar ROI/Mascaras", command=self.reset_anon, state="disabled", fg_color="#444444")
        self.btn_reset.pack(pady=6)

        self.progressbar = ctk.CTkProgressBar(self, width=640)
        self.progressbar.set(0)
        self.progressbar.pack(pady=16)

        ok = self._init_workspace()
        if not ok:
            return

        self._bind_preference_events()
        self._on_mode_change(self.output_mode_var.get())
        self._refresh_status()

    def _bind_preference_events(self):
        for variable in [self.p4d_sweep_cm_var, self.p4d_z_slices_var, self.p4d_clip_duration_var, self.p4d_clip_start_var]:
            variable.trace_add("write", lambda *_: self._save_preferences())

    def _refresh_status(self, extra_message: str | None = None):
        parts = [f"Workspace: {self.WORKSPACE_DIR}", f"Modo: {self.output_mode_var.get()}"]
        if self.video_actual:
            parts.insert(0, f"Cargado: {os.path.basename(self.video_actual)}")
        if extra_message:
            parts.append(extra_message)
        self.status_label.configure(text=" | ".join(parts), text_color="white")

    def _save_preferences(self):
        self.cfg["opus_phase_distribution"] = self.opus_phase_var.get()
        self.cfg["opus_output_size"] = self.opus_size_var.get()
        self.cfg["opus_intervals"] = self.opus_intervals_var.get()
        self.cfg["opus_start_pct"] = self.opus_start_var.get()
        self.cfg["opus_end_pct"] = self.opus_end_var.get()
        self.cfg["output_mode"] = self.output_mode_var.get()
        self.cfg["mask_mode"] = self.mask_mode_var.get()
        self.cfg["p4d_motion"] = "Lineal"
        self.cfg["p4d_sweep_cm"] = self.p4d_sweep_cm_var.get()
        self.cfg["p4d_z_slices"] = self.p4d_z_slices_var.get()
        self.cfg["p4d_clip_duration_s"] = self.p4d_clip_duration_var.get()
        self.cfg["p4d_clip_start_pct"] = self.p4d_clip_start_var.get()
        self.cfg["p4d_fan_angle_deg"] = "0"
        if getattr(self, "WORKSPACE_DIR", None):
            self.cfg["workspace_dir"] = self.WORKSPACE_DIR
        save_config(self.cfg)

    def _open_folder(self, path: str):
        if not os.path.isdir(path):
            messagebox.showerror("Error", f"La carpeta no existe:\n{path}")
            return
        os.startfile(path)

    def cambiar_workspace(self):
        selected = filedialog.askdirectory(title="Selecciona una nueva carpeta de trabajo (Workspace)")
        if not selected:
            return
        try:
            self.DATA_DIR, self.OUT_DIR, self.PRESETS_DIR = ensure_workspace_dirs(selected)
        except Exception as exc:
            messagebox.showerror("Error", f"No se pudo usar la carpeta seleccionada:\n{exc}")
            return

        self.WORKSPACE_DIR = selected
        self._save_preferences()
        self._refresh_status("Workspace actualizado")

    def abrir_carpeta_salida(self):
        self._open_folder(self.OUT_DIR)


    def _latest_pseudo4d_manifest(self):
        latest_manifest = None
        latest_mtime = -1.0
        for root, _, files in os.walk(self.OUT_DIR):
            if "manifest.json" not in files:
                continue
            candidate = os.path.join(root, "manifest.json")
            try:
                with open(candidate, "r", encoding="utf-8") as f:
                    manifest = json.load(f)
            except Exception:
                continue
            if manifest.get("mode") != "pseudo4d_clips":
                continue
            mtime = os.path.getmtime(candidate)
            if mtime > latest_mtime:
                latest_mtime = mtime
                latest_manifest = candidate
        return latest_manifest

    def _seleccionar_manifest_pseudo4d(self):
        suggested = self._latest_pseudo4d_manifest()
        if suggested and messagebox.askyesno(
            "Abrir ultimo dataset",
            f"Se encontro un dataset Pseudo 4D reciente:\n{suggested}\n\nQuieres abrirlo directamente?",
        ):
            return suggested

        path = filedialog.askopenfilename(
            title="Selecciona manifest.json de un dataset Pseudo 4D",
            initialdir=os.path.dirname(suggested) if suggested else self.OUT_DIR,
            filetypes=[("Archivos JSON", "*.json")],
        )
        return path

    def previsualizar_dataset_pseudo4d(self):
        manifest_path = self._seleccionar_manifest_pseudo4d()
        if not manifest_path:
            return

        if not manifest_path.lower().endswith(".json"):
            messagebox.showerror("Error", "Selecciona un archivo manifest.json valido.")
            return

        manifest = None
        read_error = None
        for encoding in ("utf-8", "utf-8-sig", "cp1252", "latin-1"):
            try:
                with open(manifest_path, "r", encoding=encoding) as f:
                    manifest = json.load(f)
                break
            except Exception as exc:
                read_error = exc

        if manifest is None:
            messagebox.showerror("Error", f"No se pudo leer el manifest:\n{read_error}")
            return

        if manifest.get("mode") != "pseudo4d_clips":
            messagebox.showerror("Error", "El archivo seleccionado no corresponde a un dataset Pseudo 4D valido.")
            return

        clips_dir = os.path.join(os.path.dirname(manifest_path), manifest.get("clips_dir", "clips"))
        clips = manifest.get("clips", [])
        if not clips:
            messagebox.showerror("Error", "El dataset no contiene clips para previsualizar.")
            return

        entries = []
        for item in clips:
            if isinstance(item, dict):
                file_name = item.get("file")
                position = item.get("position")
            else:
                file_name = item
                position = None
            if not file_name:
                continue
            entries.append((file_name, position))

        if not entries:
            messagebox.showerror("Error", "No se encontraron nombres de clips validos en el manifest.")
            return

        idx = 0
        while True:
            file_name, position = entries[idx]
            clip_path = os.path.join(clips_dir, file_name)
            if not os.path.isfile(clip_path):
                messagebox.showerror("Error", f"No se encontro el clip:\n{clip_path}")
                return

            title = f"Pseudo 4D Viewer | Z {idx + 1}/{len(entries)}"
            if position is not None:
                title += f" | pos {position}"

            cap = cv2.VideoCapture(clip_path)
            if not cap.isOpened():
                messagebox.showerror("Error", f"No se pudo abrir el clip:\n{clip_path}")
                return

            while True:
                ret, frame = cap.read()
                if not ret:
                    cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                    ret, frame = cap.read()
                    if not ret:
                        break

                overlay = frame.copy()
                help_text = "N: siguiente | P: anterior | Q/Esc: salir"
                cv2.rectangle(overlay, (12, 12), (500, 54), (0, 0, 0), -1)
                cv2.putText(overlay, help_text, (24, 42), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (255, 255, 255), 2, cv2.LINE_AA)
                cv2.imshow(title, overlay)
                key = cv2.waitKey(20) & 0xFF
                if key in (27, ord('q'), ord('Q')):
                    cap.release()
                    cv2.destroyWindow(title)
                    return
                if key in (ord('n'), ord('N'), 83):
                    idx = min(len(entries) - 1, idx + 1)
                    break
                if key in (ord('p'), ord('P'), 81):
                    idx = max(0, idx - 1)
                    break

            cap.release()
            cv2.destroyWindow(title)

    def _init_workspace(self) -> bool:
        ws = self.cfg.get("workspace_dir")

        if (not ws) or (not os.path.isdir(ws)):
            suggested = default_workspace_dir()
            use_suggested = messagebox.askyesno(
                "Configurar carpeta de trabajo",
                "Esta aplicacion necesita una carpeta de trabajo para leer videos y guardar volumenes.\n\n"
                f"Ubicacion sugerida:\n{suggested}\n\n"
                "Quieres usar esta ubicacion?",
            )

            if use_suggested:
                ws = suggested
            else:
                ws = filedialog.askdirectory(title="Elige la carpeta de trabajo (Workspace)")
                if not ws:
                    messagebox.showerror("Cancelado", "No se selecciono carpeta de trabajo. La aplicacion se cerrara.")
                    self.destroy()
                    return False

            try:
                ensure_workspace_dirs(ws)
            except Exception as e:
                messagebox.showerror(
                    "Error creando carpetas",
                    f"No se pudo crear la estructura del workspace en:\n{ws}\n\nDetalle:\n{e}\n\n"
                    "Sugerencia: elige una carpeta distinta (por ejemplo C:\\Cube_Workspace o D:\\Cube_Workspace).",
                )
                ws2 = filedialog.askdirectory(title="Elige otra carpeta de trabajo (Workspace)")
                if not ws2:
                    self.destroy()
                    return False
                ws = ws2
                try:
                    ensure_workspace_dirs(ws)
                except Exception as e2:
                    messagebox.showerror("Error creando carpetas", f"Tampoco se pudo crear la estructura en:\n{ws}\n\nDetalle:\n{e2}")
                    self.destroy()
                    return False

        self.WORKSPACE_DIR = ws
        try:
            self.DATA_DIR, self.OUT_DIR, self.PRESETS_DIR = ensure_workspace_dirs(ws)
        except Exception as e:
            messagebox.showerror("Error creando carpetas", f"No se pudo crear la estructura del workspace en:\n{ws}\n\nDetalle:\n{e}")
            self.destroy()
            return False

        self._save_preferences()
        return True

    def _update_temporal_controls(self):

        is_opus = (
            self.output_mode_var.get() == MODE_OPUS_4D
        )

        available = bool(
            is_opus
            and self.video_actual
            and not is_dicom_source(
                self.video_actual
            )
            and os.path.splitext(
                self.video_actual
            )[1].lower() != ".dcm"
        )

        self.btn_temporal.configure(
            state="normal" if available else "disabled"
        )

        active = (
            available
            and self.temporal_range is not None
        )

        self.btn_temporal_reset.configure(
            state="normal" if active else "disabled"
        )

        if active:
            first, last = self.temporal_range
            count = last - first + 1
            if self.temporal_mode == "Ping-Pong":
                count = 2 * count - 2

            self.temporal_label.configure(
                text=f"F{first}-F{last} | "
                     f"{self.temporal_mode} | {count} frames",
                text_color="#79D7A3"
            )

        elif not is_opus:
            self.temporal_label.configure(
                text="Disponible en OPUS 4D",
                text_color="gray"
            )

        elif self.video_actual and not available:
            self.temporal_label.configure(
                text="Editor DICOM no habilitado",
                text_color="gray"
            )

        else:
            self.temporal_label.configure(
                text="Rango porcentual",
                text_color="gray"
            )

    def abrir_spatial_sweep(self):

        try:

            if (
                self.spatial_sweep_process is not None
                and self.spatial_sweep_process.poll() is None
            ):
                messagebox.showinfo(
                    "Spatial Sweep Editor",
                    "El editor ya se encuentra abierto.",
                    parent=self
                )
                return

            editor_path = (
                Path(__file__).resolve().parent
                / "spatial_sweep_editor.py"
            )

            if not editor_path.is_file():
                raise FileNotFoundError(
                    f"No se encontro el editor: {editor_path}"
                )

            self.spatial_sweep_process = subprocess.Popen(
                [sys.executable, str(editor_path)],
                cwd=str(editor_path.parent)
            )

            self.logger.info(
                "Spatial Sweep Editor iniciado. PID: %s",
                self.spatial_sweep_process.pid
            )

        except Exception as exc:

            self.logger.exception(
                "Error al abrir Spatial Sweep Editor"
            )

            messagebox.showerror(
                "Spatial Sweep Editor",
                str(exc),
                parent=self
            )

    def abrir_editor_temporal(self):

        if not self.video_actual:
            return

        if self.output_mode_var.get() != MODE_OPUS_4D:
            return

        try:
            result = select_temporal_range(
                self,
                self.video_actual,
                initial_range=self.temporal_range,
                initial_mode=self.temporal_mode
            )

            if result is not None:
                first, last, mode = result
                self.temporal_range = (first, last)
                self.temporal_mode = mode
                self._update_temporal_controls()
                self._refresh_status(
                    "Segmento temporal aplicado"
                )

        except Exception as exc:
            self.logger.exception(
                "Error en editor temporal"
            )

            messagebox.showerror(
                "Editor temporal",
                str(exc),
                parent=self
            )

    def reset_temporal(self):

        self.temporal_range = None
        self.temporal_mode = "Directa"
        self._update_temporal_controls()
        self._refresh_status(
            "Seleccion temporal restablecida"
        )

    def _on_mode_change(self, selected_mode: str):

        if selected_mode == MODE_ANON_AVI:
            self.btn_scale511.pack(
                after=self.btn_procesar,
                pady=6
            )
        else:
            self.btn_scale511.pack_forget()

        self.btn_roi.configure(
            text="3. ROI OPCIONAL (511x511)"
            if selected_mode == MODE_OPUS_4D
            else "3. DEFINIR RECORTE (ROI)"
        )
        # Mostrar solamente los controles que corresponden al modo actual.
        # Ocultar el panel inactivo evita que el boton de exportacion quede
        # fuera de la altura visible de la ventana.
        if selected_mode == MODE_OPUS_4D:
            self.p4d_frame.pack_forget()
            self.opus_frame.pack(fill="x", padx=12, pady=(0, 12))
        elif selected_mode == MODE_PSEUDO_4D:
            self.opus_frame.pack_forget()
            self.p4d_frame.pack(fill="x", padx=12, pady=(0, 12))
        else:
            self.opus_frame.pack_forget()
            self.p4d_frame.pack_forget()
        if selected_mode == MODE_PSEUDO_4D:
            self.mode_hint.configure(
                text=(
                    "Pseudo 4D: conserva el AVI como base temporal y exporta micro clips por posicion Z.\n"
                    "Cada clip mantiene el movimiento original del video y solo cambia su posicion espacial sintetica lineal."
                )
            )
            self.btn_procesar.configure(text="6. GENERAR PSEUDO 4D (CLIPS)")
            self._set_p4d_controls_state("normal")
        elif selected_mode == MODE_OPUS_4D:
            self.mode_hint.configure(text="Experimental: genera intervalos temporales AVI y TXT para OPUS. Los fotogramas no son cortes 3D reales.")
            self.btn_procesar.configure(text="6. PREPARAR OPUS 4D (AVI + TXT)")
            self._set_p4d_controls_state("disabled")
        elif selected_mode == MODE_ANON_AVI:
            self.mode_hint.configure(
                text="Recorte nativo AVI sin relleno. Escalado proporcional opcional a 511 x 511 px."
            )
            self.btn_procesar.configure(
                text="6. EXPORTAR RECORTE NATIVO (FFV1)"
            )
            self._set_p4d_controls_state("disabled")
        else:
            self.mode_hint.configure(
                text=(
                    "Pseudo 3D: usa el pipeline actual de volumen navegable. Convierte la secuencia cargada en un volumen .nrrd\n"
                    "y aplica compatibilidad automatica para OPUS cuando el caso es demasiado grande."
                )
            )
            self.btn_procesar.configure(text="6. GENERAR PSEUDO 3D (.NRRD)")
            self._set_p4d_controls_state("disabled")

        self._update_temporal_controls()
        self._save_preferences()
        self._refresh_status()

    def _set_p4d_controls_state(self, state: str):
        widgets = [self.p4d_sweep_entry, self.p4d_z_entry, self.p4d_clip_entry, self.p4d_start_entry]
        for widget in widgets:
            widget.configure(state=state)

        text_color = "white" if state == "normal" else "gray"
        self.p4d_motion.configure(text_color=text_color)
        for label in [self.p4d_motion_label, self.p4d_sweep_label, self.p4d_z_label, self.p4d_clip_label, self.p4d_start_label]:
            label.configure(text_color=text_color)
        self.p4d_note.configure(text_color="gray")

    def _update_mask_mode(self):
        self.mask_mode = self.mask_mode_var.get()
        self._save_preferences()

    def reset_anon(self):
        self.crop_roi = None
        self.mask_rects = []
        self._refresh_status("Anonimizacion reiniciada")

    def _leer_frame_medio(self):
        if not self.video_actual:
            return None
        if is_dicom_source(self.video_actual):
            try:
                return read_dicom_middle_frame(
                    self.video_actual
                )
            except Exception as exc:
                self.logger.exception(
                    "Error leyendo fotograma DICOM"
                )
                messagebox.showerror(
                    "Error DICOM",
                    str(exc)
                )
                return None

        return read_middle_frame(self.video_actual)

    def _aplicar_anonimizacion(self, frame):
        return apply_anonymization(frame, self.crop_roi, self.mask_rects, self.mask_mode)

    def _select_fixed_opus_roi(self, disp):
        size = 511
        height, width = disp.shape[:2]

        if width < size or height < size:
            messagebox.showerror(
                "ROI OPUS 4D",
                f"Imagen original: {width}x{height} px. "
                "Se requiere un minimo de 511x511 px."
            )
            return None

        pos = {
            "x": (width - size) // 2,
            "y": (height - size) // 2,
            "drag": False,
            "dx": 0,
            "dy": 0,
        }

        if self.crop_roi is not None:
            rx, ry, rw, rh = self.crop_roi
            if rw == size and rh == size:
                pos["x"] = max(0, min(rx, width - size))
                pos["y"] = max(0, min(ry, height - size))

        def move_to(x, y):
            pos["x"] = max(0, min(int(x), width - size))
            pos["y"] = max(0, min(int(y), height - size))

        def mouse_callback(event, mx, my, flags, param):
            if event == cv2.EVENT_LBUTTONDOWN:
                inside = (
                    pos["x"] <= mx < pos["x"] + size
                    and pos["y"] <= my < pos["y"] + size
                )

                if inside:
                    pos["dx"] = mx - pos["x"]
                    pos["dy"] = my - pos["y"]
                else:
                    pos["dx"] = size // 2
                    pos["dy"] = size // 2
                    move_to(mx - pos["dx"], my - pos["dy"])

                pos["drag"] = True

            elif event == cv2.EVENT_MOUSEMOVE and pos["drag"]:
                move_to(mx - pos["dx"], my - pos["dy"])

            elif event == cv2.EVENT_LBUTTONUP:
                if pos["drag"]:
                    move_to(mx - pos["dx"], my - pos["dy"])
                pos["drag"] = False

        win = "ROI 511x511 | Enter=OK | Esc=Cancelar"

        cv2.namedWindow(win, cv2.WINDOW_NORMAL)
        cv2.resizeWindow(win, min(width, 1200),
                         max(1, int(height * min(width, 1200) / width)))
        cv2.setMouseCallback(win, mouse_callback)

        try:
            while True:
                preview = disp.copy()
                x, y = pos["x"], pos["y"]

                cv2.rectangle(
                    preview,
                    (x, y),
                    (x + size - 1, y + size - 1),
                    (0, 255, 0),
                    2
                )

                cv2.putText(
                    preview,
                    f"511x511 | X:{x} Y:{y}",
                    (x + 8, y + 24),
                    cv2.FONT_HERSHEY_SIMPLEX,
                    0.6,
                    (0, 255, 0),
                    2
                )

                cv2.imshow(win, preview)
                key = cv2.waitKeyEx(20)

                if key in (10, 13):
                    return (x, y, size, size)

                if key in (27, ord("c"), ord("C")):
                    return None

                if key in (2424832, 65361):
                    move_to(x - 1, y)
                elif key in (2555904, 65363):
                    move_to(x + 1, y)
                elif key in (2490368, 65362):
                    move_to(x, y - 1)
                elif key in (2621440, 65364):
                    move_to(x, y + 1)

                if cv2.getWindowProperty(
                    win, cv2.WND_PROP_VISIBLE
                ) < 1:
                    return None

        finally:
            try:
                cv2.destroyWindow(win)
            except cv2.error:
                pass

    def definir_roi(self):

        if self.output_mode_var.get() == MODE_ANON_AVI:

            frame = self._leer_frame_medio()

            if frame is None:
                messagebox.showerror(
                    "Error",
                    "No se pudo leer el fotograma."
                )
                return

            roi = select_square_roi(
                frame,
                initial_roi=self.crop_roi
            )

            if roi is None:
                return

            x, y, w, h = map(int, roi)

            self.crop_roi = (x, y, w, h)
            self.mask_rects = []

            self._refresh_status(
                f"ROI nativo: {w} x {h} | X:{x} Y:{y}"
            )

            return

        frame = self._leer_frame_medio()
        if frame is None:
            messagebox.showerror("Error", "No se pudo leer un frame para definir el recorte.")
            return

        disp = frame
        if len(disp.shape) == 2:
            disp = to_uint8_for_display(disp)
            disp = cv2.cvtColor(disp, cv2.COLOR_GRAY2BGR)
        elif disp.dtype != np.uint8:
            g = to_uint8_for_display(cv2.cvtColor(disp, cv2.COLOR_BGR2GRAY))
            disp = cv2.cvtColor(g, cv2.COLOR_GRAY2BGR)

        if self.output_mode_var.get() == MODE_OPUS_4D:
            roi = self._select_fixed_opus_roi(disp)

            if roi is None:
                return

            self.crop_roi = roi
            self.mask_rects = []
            x, y, w, h = roi

            self._refresh_status(
                f"ROI nativo: x={x}, y={y}, w={w}, h={h}"
            )
            return

        win = "Definir ROI (Enter=OK / C=Cancelar)"
        r = cv2.selectROI(win, disp, fromCenter=False, showCrosshair=True)
        cv2.destroyWindow(win)

        x, y, w, h = map(int, r)
        if w <= 0 or h <= 0:
            self.crop_roi = None
            self._refresh_status("ROI no definido")
            return

        self.crop_roi = (x, y, w, h)
        self.mask_rects = []
        self._refresh_status(f"ROI definido: x={x}, y={y}, w={w}, h={h}")

    def definir_mascaras(self):
        frame = self._leer_frame_medio()
        if frame is None:
            messagebox.showerror("Error", "No se pudo leer un frame para definir mascaras.")
            return

        frame_roi = frame.copy()
        if self.crop_roi is not None:
            x, y, w, h = self.crop_roi
            frame_roi = frame_roi[y:y + h, x:x + w]

        if frame_roi is None or frame_roi.size == 0:
            messagebox.showerror("Error", "El ROI definido deja el frame vacio. Ajusta el recorte e intenta de nuevo.")
            return

        if len(frame_roi.shape) == 2:
            base = to_uint8_for_display(frame_roi)
            canvas = cv2.cvtColor(base, cv2.COLOR_GRAY2BGR)
        else:
            canvas = frame_roi.copy()
            if canvas.dtype != np.uint8:
                g = to_uint8_for_display(cv2.cvtColor(canvas, cv2.COLOR_BGR2GRAY))
                canvas = cv2.cvtColor(g, cv2.COLOR_GRAY2BGR)

        rects = []
        drawing = False
        x0, y0 = 0, 0

        def on_mouse(event, x, y, flags, param):
            nonlocal drawing, x0, y0, rects, canvas
            if event == cv2.EVENT_LBUTTONDOWN:
                drawing = True
                x0, y0 = x, y
            elif event == cv2.EVENT_MOUSEMOVE and drawing:
                tmp = canvas.copy()
                cv2.rectangle(tmp, (x0, y0), (x, y), (0, 255, 255), 2)
                for (a, b, c, d) in rects:
                    cv2.rectangle(tmp, (a, b), (c, d), (0, 255, 255), 2)
                cv2.imshow("Definir mascaras (Enter=OK / R=Reset / Esc=Salir)", tmp)
            elif event == cv2.EVENT_LBUTTONUP:
                drawing = False
                xa, xb = sorted([x0, x])
                ya, yb = sorted([y0, y])
                if (xb - xa) > 2 and (yb - ya) > 2:
                    rects.append((xa, ya, xb, yb))
                tmp = canvas.copy()
                for (a, b, c, d) in rects:
                    cv2.rectangle(tmp, (a, b), (c, d), (0, 255, 255), 2)
                cv2.imshow("Definir mascaras (Enter=OK / R=Reset / Esc=Salir)", tmp)

        win = "Definir mascaras (Enter=OK / R=Reset / Esc=Salir)"
        cv2.namedWindow(win)
        cv2.setMouseCallback(win, on_mouse)
        cv2.imshow(win, canvas)

        while True:
            k = cv2.waitKey(10) & 0xFF
            if k == 13:
                break
            if k == 27:
                rects = []
                break
            if k in (ord("r"), ord("R")):
                rects = []
                cv2.imshow(win, canvas)

        cv2.destroyWindow(win)

        self.mask_rects = rects
        if rects:
            self._refresh_status(f"Mascaras definidas: {len(rects)}")
        else:
            self._refresh_status("Mascaras no definidas")

    def preview_resultado(self):
        frame = self._leer_frame_medio()
        if frame is None:
            messagebox.showerror("Error", "No se pudo leer un frame para previsualizar.")
            return

        out = self._aplicar_anonimizacion(frame)
        if out is None:
            messagebox.showerror("Error", "El ROI definido deja el frame vacio. Ajusta el recorte e intenta de nuevo.")
            return

        if len(out.shape) == 2:
            disp = to_uint8_for_display(out)
        elif out.dtype != np.uint8:
            g = to_uint8_for_display(cv2.cvtColor(out, cv2.COLOR_BGR2GRAY))
            disp = cv2.cvtColor(g, cv2.COLOR_GRAY2BGR)
        else:
            disp = out

        title = "Previsualizacion - Pseudo 4D" if self.output_mode_var.get() == MODE_PSEUDO_4D else "Previsualizacion - Pseudo 3D"
        cv2.imshow(title, disp)
        cv2.waitKey(0)
        cv2.destroyWindow(title)

    def seleccionar_archivo(self):
        try:
            self.attributes("-topmost", True)
            self.update_idletasks()
            path = filedialog.askopenfilename(
                parent=self,
                initialdir=self.DATA_DIR,
                title="Selecciona AVI / MP4 / WMV / DICOM",
                filetypes=[
                    ("Archivos Medicos", "*.mp4 *.avi *.wmv *.dcm"),
                    ("DICOM", "*.dcm"),
                    ("Videos", "*.mp4 *.avi *.wmv"),
                    ("Todos", "*.*"),
                ],
            )
        finally:
            try:
                self.attributes("-topmost", False)
            except Exception:
                pass

        if not path:
            return

        self.video_actual = path
        self.temporal_range = None
        self.temporal_mode = "Directa"
        self._update_temporal_controls()

        if self.video_actual:
            self.btn_roi.configure(state="normal")
            self.btn_masks.configure(state="normal")
            self.opt_black.configure(state="normal")
            self.opt_blur.configure(state="normal")
            self.btn_previa.configure(state="normal")
            self.btn_procesar.configure(state="normal")
            self.btn_reset.configure(state="normal")
            self.crop_roi = None
            self.mask_rects = []
            self.progressbar.set(0)
            self._refresh_status("Archivo cargado")
        else:
            self._refresh_status()

    def _set_progress(self, value: float):
        self.progressbar.set(value)
        self.update_idletasks()

    def _get_pseudo4d_params(self):
        try:
            sweep_cm = float(self.p4d_sweep_cm_var.get())
            z_slices = int(self.p4d_z_slices_var.get())
            clip_duration_s = float(self.p4d_clip_duration_var.get())
            clip_start_pct = float(self.p4d_clip_start_var.get())
        except ValueError as exc:
            raise RuntimeError("Los parametros de Pseudo 4D deben ser numericos.") from exc

        if sweep_cm <= 0:
            raise RuntimeError("El barrido simulado debe ser mayor que 0 cm.")
        if z_slices < 2:
            raise RuntimeError("Pseudo 4D necesita al menos 2 posiciones en Z.")
        if clip_duration_s < 0.2:
            raise RuntimeError("La duracion del microclip debe ser al menos 0.2 s.")
        if clip_start_pct < 0 or clip_start_pct > 100:
            raise RuntimeError("El inicio del microclip debe estar entre 0 y 100%.")

        return {
            "motion_type": "Lineal",
            "sweep_cm": sweep_cm,
            "z_slices": z_slices,
            "clip_duration_s": clip_duration_s,
            "clip_start_pct": clip_start_pct,
            "fan_angle_deg": 0.0,
        }


    def exportar_recorte_nativo(self):

        try:

            if self.mask_rects:
                raise ValueError(
                    "El motor nativo todavia no admite mascaras."
                )

            source = self.video_actual
            dicom_source = is_dicom_source(source)

            info = (
                probe_dicom(source)
                if dicom_source
                else probe_video(source)
            )

            roi = self.crop_roi or (
                0, 0, info["width"], info["height"]
            )

            base = os.path.splitext(
                os.path.basename(source)
            )[0]

            destination = filedialog.asksaveasfilename(
                parent=self,
                title="Guardar recorte nativo AVI",
                initialdir=self.OUT_DIR,
                initialfile=base + "_ROI_FFV1.avi",
                defaultextension=".avi",
                filetypes=[("AVI", "*.avi")]
            )

            if not destination:
                return

            self.progressbar.set(0.1)
            self._refresh_status("Procesando recorte nativo...")
            self.update_idletasks()

            if dicom_source:

                result = export_dicom_ffv1(
                    source,
                    destination,
                    roi=roi,
                    progress_callback=self._set_progress
                )

            else:

                result = crop_native(
                    source,
                    destination,
                    roi
                )

            if not result["valid"]:
                raise RuntimeError(
                    "La validacion del recorte no fue superada."
                )

            exported = result["exported"]
            pixels = (
                {"identical_frames": result["identical_frames"]}
                if dicom_source
                else result["pixel_validation"]
            )

            self.progressbar.set(1.0)

            messagebox.showinfo(
                "Recorte nativo validado",
                f"Archivo: {destination}\\n"
                f"Resolucion: {exported['width']} x {exported['height']}\\n"
                f"FPS: {exported['fps']:.6f}\\n"
                f"Frames: {exported['frame_count']}\\n"
                f"Frames identicos: {pixels['identical_frames']}\\n"
                f"Codec: {exported['codec']}\\n\\n"
                "Revise posibles datos del paciente visibles en la imagen."
            )

            self._refresh_status(
                "Recorte nativo validado"
            )

        except Exception as exc:

            self.progressbar.set(0)

            messagebox.showerror(
                "Error de exportacion",
                str(exc)
            )


    def escalar_archivo_511(self):

        try:

            source = filedialog.askopenfilename(
                parent=self,
                title="Seleccionar AVI previamente recortado",
                initialdir=self.OUT_DIR,
                filetypes=[("AVI", "*.avi")]
            )

            if not source:
                return

            base = os.path.splitext(
                os.path.basename(source)
            )[0]

            destination = filedialog.asksaveasfilename(
                parent=self,
                title="Guardar archivo escalado",
                initialdir=os.path.dirname(source),
                initialfile=base + "_511x511.avi",
                defaultextension=".avi",
                filetypes=[("AVI", "*.avi")]
            )

            if not destination:
                return

            self.progressbar.set(0.1)
            self._refresh_status("Escalando a 511 x 511...")
            self.update_idletasks()

            result = scale_to_square(
                source,
                destination,
                size=511
            )

            if not result["valid"]:
                raise RuntimeError(
                    "La validacion del escalado no fue superada."
                )

            exported = result["exported"]

            self.progressbar.set(1.0)

            messagebox.showinfo(
                "Escalado validado",
                f"Archivo: {destination}\\n"
                f"Resolucion: 511 x 511 px\\n"
                f"Area util: {result['useful_width']} x "
                f"{result['useful_height']}\\n"
                f"Interpolacion: {result['interpolation']}\\n"
                f"FPS: {exported['fps']:.6f}\\n"
                f"Frames: {exported['frame_count']}\\n\\n"
                "Archivo de origen conservado."
            )

            self._refresh_status(
                "Escalado 511 x 511 validado"
            )

        except Exception as exc:

            self.progressbar.set(0)

            messagebox.showerror(
                "Error de escalado",
                str(exc)
            )


    def iniciar_proceso(self):
        if not self.video_actual:
            messagebox.showwarning("Atencion", "Primero carga un archivo.")
            return

        nombre_base = os.path.basename(self.video_actual)
        base_sin_ext = os.path.splitext(nombre_base)[0]

        try:
            if is_dicom_source(self.video_actual):

                mode = self.output_mode_var.get()

                if mode == MODE_ANON_AVI:

                    if self.mask_rects:
                        messagebox.showwarning(
                            "Mascaras DICOM",
                            "El motor DICOM nativo aun no admite "
                            "mascaras. Elimine las mascaras o "
                            "utilice un ROI que excluya los datos."
                        )
                        return

                    self.exportar_recorte_nativo()
                    return

                if mode == MODE_OPUS_4D:
                    messagebox.showwarning(
                        "DICOM - OPUS 4D",
                        "Exporte primero el DICOM como AVI FFV1 "
                        "en el modo Archivo anonimizado. "
                        "Luego cargue el AVI generado."
                    )
                    return

                if os.path.splitext(
                    self.video_actual
                )[1].lower() != ".dcm":
                    messagebox.showwarning(
                        "DICOM",
                        "Para este modo, convierta primero "
                        "el archivo DICOM a AVI FFV1."
                    )
                    return

            if self.output_mode_var.get() == MODE_OPUS_4D:
                intervals = int(self.opus_intervals_var.get())

                if not 2 <= intervals <= 32:
                    raise ValueError("Intervalos permitidos: de 2 a 32.")


                phase_distribution = (
                    "uniform"
                    if self.opus_phase_var.get() == "Uniforme"
                    else "native"
                )

                phase_suffix = (
                    "uniforme"
                    if phase_distribution == "uniform"
                    else "native"
                )

                start_frame = None
                end_frame = None
                temporal_suffix = ""
                playback_mode = "Directa"

                if self.temporal_range is not None:

                    start_frame, end_frame = self.temporal_range

                    playback_mode = self.temporal_mode
                    count = end_frame - start_frame + 1
                    if playback_mode == "Ping-Pong":
                        count = 2 * count - 2

                    if count < intervals:
                        raise ValueError(
                            f"Segmento: {count} frames. "
                            f"Intervalos: {intervals}. "
                            "Reduzca los intervalos o amplie el segmento."
                        )

                    temporal_suffix = (
                        f"_F{start_frame}-F{end_frame}"
                    )
                    temporal_suffix += {
                        "Directa": "",
                        "Inversa": "_inversa",
                        "Ping-Pong": "_pingpong",
                    }[playback_mode]

                    start_pct = 0.0
                    end_pct = 100.0

                else:
                    start_pct = float(self.opus_start_var.get())
                    end_pct = float(self.opus_end_var.get())

                output_dir = os.path.join(
                    self.OUT_DIR,
                    base_sin_ext
                    + temporal_suffix
                    + f"_opus4d_{intervals:03d}_{phase_suffix}"
                )

                output_size = None
                self._save_preferences()
                summary = prepare_opus4d_intervals(
                    video_path=self.video_actual,
                    output_dir=output_dir,
                    crop_roi=self.crop_roi,
                    mask_rects=self.mask_rects,
                    mask_mode=self.mask_mode,
                    interval_count=intervals,
                    output_size=output_size,
                    start_pct=start_pct,
                    end_pct=end_pct,
                    progress_callback=self._set_progress,
                    phase_distribution=phase_distribution,
                    start_frame=start_frame,
                    end_frame=end_frame,
                    playback_mode=playback_mode,
                )
                messagebox.showinfo(
                    "Intervalos OPUS 4D preparados",
                    f"Carpeta: {summary.output_dir}\nTXT: {summary.list_path}\n"
                    f"Intervalos: {summary.interval_count}\n"
                    "Abra Info > Academic > Course Creator > Create 4D Volume en OPUS y seleccione el TXT.\n\n"
                    "PRUEBA EXPERIMENTAL: los cortes son fotogramas temporales, no un volumen espacial real."
                )
                self._refresh_status("OPUS 4D preparado")
                return
            if (
                self.output_mode_var.get() == MODE_ANON_AVI
                and os.path.splitext(self.video_actual)[1].lower() == ".avi"
                and not self.mask_rects
            ):
                self.exportar_recorte_nativo()
                return

            if self.output_mode_var.get() == MODE_ANON_AVI:

                proceed = messagebox.askyesno(
                    "Exportador anterior",
                    "El motor nativo todavia no admite este formato "
                    "o las mascaras seleccionadas.\\n\\n"
                    "Desea utilizar el exportador AVI MJPG anterior?"
                )

                if not proceed:
                    return

                output_path = os.path.join(self.OUT_DIR, base_sin_ext + "_anonimizado_MJPG.avi")
                summary = export_anonymized_avi(
                    video_path=self.video_actual,
                    output_path=output_path,
                    crop_roi=self.crop_roi,
                    mask_rects=self.mask_rects,
                    mask_mode=self.mask_mode,
                    progress_callback=self._set_progress,
                )
                self.progressbar.set(1.0)
                messagebox.showinfo("AVI exportado",
                    f"Archivo: {summary.output_path}\nFotogramas: {summary.frame_count}\nFPS: {summary.fps:.2f}\n"
                    f"Resolucion: {summary.frame_size[0]} x {summary.frame_size[1]}\nCodec: {summary.codec}\n\n"
                    "IMPORTANTE: revise todos los fotogramas para confirmar que no haya datos del paciente.")
                self._refresh_status(f"Exportado: {os.path.basename(summary.output_path)}")
                return
            if self.output_mode_var.get() == MODE_PSEUDO_4D:
                params = self._get_pseudo4d_params()
                output_dir = os.path.join(self.OUT_DIR, base_sin_ext + "_pseudo4d")
                summary = export_pseudo4d_clips(
                    video_path=self.video_actual,
                    output_dir=output_dir,
                    crop_roi=self.crop_roi,
                    mask_rects=self.mask_rects,
                    mask_mode=self.mask_mode,
                    motion_type=params["motion_type"],
                    sweep_cm=params["sweep_cm"],
                    z_slices=params["z_slices"],
                    fan_angle_deg=params["fan_angle_deg"],
                    clip_duration_s=params["clip_duration_s"],
                    clip_start_pct=params["clip_start_pct"],
                    progress_callback=self._set_progress,
                )
                self.progressbar.set(1.0)
                lines = [
                    f"Pseudo 4D exportado correctamente:\n{summary.output_dir}",
                    "",
                    f"Manifest: {summary.manifest_path}",
                    f"Clips: {summary.clip_count}",
                    f"Duracion microclip: {summary.clip_duration_s:.2f} s",
                    f"Inicio microclip: {summary.clip_start_pct:.1f}%",
                    f"Frames por clip: {summary.frames_per_clip}",
                    f"FPS: {summary.fps:.2f}",
                    f"Tamano frame: {summary.frame_size[0]} x {summary.frame_size[1]}",
                    f"Movimiento: {summary.motion_type}",
                    f"Barrido simulado: {summary.sweep_cm} cm",
                ]
                messagebox.showinfo("Exito", "\n".join(lines))
                self._refresh_status(f"Exportado: {os.path.basename(summary.output_dir)}")
                return

            output_path = os.path.join(self.OUT_DIR, base_sin_ext + ".nrrd")
            summary = process_to_nrrd(
                video_path=self.video_actual,
                output_path=output_path,
                crop_roi=self.crop_roi,
                mask_rects=self.mask_rects,
                mask_mode=self.mask_mode,
                progress_callback=self._set_progress,
            )
            self.progressbar.set(1.0)

            lines = [
                f"NRRD creado correctamente:\n{summary.output_path}",
                "",
                f"Dimensiones originales (W, H, Z): {summary.original_shape}",
                f"Dimensiones exportadas (W, H, Z): {summary.final_shape}",
                f"Spacing estimado XY: {summary.spacing_xy} mm | Z: {summary.spacing_z} mm",
                f"Encoding NRRD: {summary.encoding}",
            ]
            if summary.resized_for_opus:
                lines.extend(["", "Compatibilidad OPUS aplicada automaticamente.", f"Motivo: {summary.resize_reason}"])

            messagebox.showinfo("Exito", "\n".join(lines))
            self._refresh_status(f"Exportado: {os.path.basename(summary.output_path)}")
        except Exception as e:
            self.logger.exception("Error procesando %s", self.video_actual)
            messagebox.showerror("Error", f"{e}\n\nSe guardo detalle tecnico en:\n{app_log_path()}")


def main():
    app = CubeSimulator()
    app.mainloop()


if __name__ == "__main__":
    try:
        main()
    except Exception:
        get_logger().exception("Unhandled application error")
        messagebox.showerror("Error fatal", f"Ocurrio un error no controlado.\n\nRevisa el log en:\n{app_log_path()}\n\n{traceback.format_exc()}")
