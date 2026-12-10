
"""
Cube Simulator - Spatial Sweep Mask Editor
Version 0.2.0

Interactive rectangular black masks.
Coordinates are stored in original video pixels:
(x, y, width, height).
"""

import tkinter as tk
import customtkinter as ctk
from tkinter import messagebox


class SpatialSweepMasks:

    HANDLE_SIZE = 5

    SELECTED_COLOR = "#FFB74D"
    NORMAL_COLOR = "#42A5F5"

    def __init__(self, editor):

        self.editor = editor
        self.canvas = editor.canvas

        self.masks = []
        self.selected = None

        self.mode = "select"
        self.preview = False

        self.transform = None
        self.drag = None
        self.draft = None

        self.count_var = tk.StringVar(
            master=editor,
            value="Mascaras: 0"
        )

        self._build_toolbar()
        self._bind_events()

    # ==========================================
    # TOOLBAR
    # ==========================================


    def _build_toolbar(self):

        toolbar = ctk.CTkFrame(
            self.editor.tools_panel
        )

        toolbar.grid(
            row=1,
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
            text="02 - ANONIMIZACION",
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

        self.buttons = {}

        controls = [
            (
                "add",
                "Anadir mascara",
                self.activate_add
            ),
            (
                "select",
                "Seleccionar",
                self.activate_select
            ),
            (
                "delete",
                "Eliminar",
                self.delete_selected
            ),
            (
                "clear",
                "Eliminar todas",
                self.clear_all
            ),
            (
                "preview",
                "Vista previa",
                self.toggle_preview
            ),
        ]

        for row, (key, text, command) in enumerate(
            controls, start=1
        ):

            button = ctk.CTkButton(
                toolbar,
                text=text,
                command=command,
                state="disabled"
            )

            button.grid(
                row=row,
                column=0,
                padx=8,
                pady=4,
                sticky="ew"
            )

            self.buttons[key] = button

        ctk.CTkLabel(
            toolbar,
            textvariable=self.count_var
        ).grid(
            row=6,
            column=0,
            padx=8,
            pady=(5, 10)
        )


    def _bind_events(self):

        self.canvas.bind(
            "<ButtonPress-1>",
            self._mouse_down,
            add="+"
        )

        self.canvas.bind(
            "<B1-Motion>",
            self._mouse_move,
            add="+"
        )

        self.canvas.bind(
            "<ButtonRelease-1>",
            self._mouse_up,
            add="+"
        )

        self.canvas.bind(
            "<Delete>",
            lambda event: self.delete_selected(),
            add="+"
        )

        self.canvas.bind(
            "<Escape>",
            lambda event: self.cancel_action(),
            add="+"
        )

    # ==========================================
    # STATE MANAGEMENT
    # ==========================================

    def reset_for_video(self):

        self.masks.clear()

        self.selected = None
        self.mode = "select"
        self.preview = False

        self.transform = None
        self.drag = None
        self.draft = None

        self.canvas.configure(cursor="arrow")

        self.buttons["preview"].configure(
            text="Vista previa"
        )

        for button in self.buttons.values():
            button.configure(state="normal")

        self._refresh_count()

    def get_masks(self):

        return [
            tuple(mask)
            for mask in self.masks
        ]

    def _refresh_count(self):

        text = f"Mascaras: {len(self.masks)}"

        if self.selected is not None:

            if 0 <= self.selected < len(self.masks):

                x, y, w, h = self.masks[
                    self.selected
                ]

                text += (
                    f" | M{self.selected + 1}: "
                    f"{w}x{h}"
                )

        self.count_var.set(text)

    def _refresh(self):

        self._refresh_count()
        self.editor._render_preview()

    def _status(self, text):

        self.editor.status_var.set(text)

    def _cancel_drag(self):

        if self.drag is not None:

            if self.drag["type"] in (
                "move", "resize"
            ):

                index = self.drag["index"]

                if index < len(self.masks):

                    self.masks[index] = (
                        self.drag["original"]
                    )

        self.drag = None
        self.draft = None

    def _exit_preview(self):

        self.preview = False

        self.buttons["preview"].configure(
            text="Vista previa"
        )

    def activate_add(self):

        if self.editor.source is None:
            return

        self.editor._pause()

        self._cancel_drag()
        self._exit_preview()

        self.mode = "add"
        self.selected = None

        self.canvas.configure(
            cursor="crosshair"
        )

        self._status(
            "Arrastre el raton para dibujar "
            "una mascara negra."
        )

        self._refresh()

    def activate_select(self):

        if self.editor.source is None:
            return

        self.editor._pause()

        self._cancel_drag()
        self._exit_preview()

        self.mode = "select"

        self.canvas.configure(cursor="arrow")

        self._status(
            "Seleccione una mascara para "
            "moverla o redimensionarla."
        )

        self._refresh()

    def cancel_action(self):

        self._cancel_drag()

        self.mode = "select"

        self.canvas.configure(cursor="arrow")

        self._refresh()

    def delete_selected(self):

        if self.selected is None:
            return

        self.editor._pause()
        self._cancel_drag()

        if 0 <= self.selected < len(self.masks):

            del self.masks[self.selected]

        self.selected = None

        self._status("Mascara eliminada.")

        self._refresh()

    def clear_all(self):

        if not self.masks:
            return

        self.editor._pause()

        confirmed = messagebox.askyesno(
            "Eliminar mascaras",
            "Desea eliminar todas las mascaras?",
            parent=self.editor
        )

        if not confirmed:
            return

        self._cancel_drag()

        self.masks.clear()

        self.selected = None

        self._status(
            "Todas las mascaras eliminadas."
        )

        self._refresh()

    def toggle_preview(self):

        if self.editor.source is None:
            return

        self.editor._pause()
        self._cancel_drag()

        self.preview = not self.preview

        self.mode = "select"

        self.canvas.configure(cursor="arrow")

        self.buttons["preview"].configure(
            text=(
                "Editar mascaras"
                if self.preview
                else "Vista previa"
            )
        )

        self._status(
            "Vista previa de anonimizacion."
            if self.preview
            else "Modo de edicion de mascaras."
        )

        self._refresh()

    # ==========================================
    # COORDINATE TRANSFORMATION
    # ==========================================

    def set_transform(
        self,
        left,
        top,
        preview_w,
        preview_h,
        source_w,
        source_h
    ):

        self.transform = {
            "left": left,
            "top": top,
            "preview_w": preview_w,
            "preview_h": preview_h,
            "source_w": source_w,
            "source_h": source_h,
        }

    def _to_source(self, cx, cy, clamp=False):

        if self.transform is None:
            return None

        t = self.transform

        x = (
            (cx - t["left"])
            * t["source_w"]
            / t["preview_w"]
        )

        y = (
            (cy - t["top"])
            * t["source_h"]
            / t["preview_h"]
        )

        if not clamp:

            if not (
                0 <= x <= t["source_w"]
                and
                0 <= y <= t["source_h"]
            ):
                return None

        x = max(
            0,
            min(t["source_w"], round(x))
        )

        y = max(
            0,
            min(t["source_h"], round(y))
        )

        return x, y

    def _to_canvas(self, x, y):

        t = self.transform

        cx = (
            t["left"]
            + x * t["preview_w"]
            / t["source_w"]
        )

        cy = (
            t["top"]
            + y * t["preview_h"]
            / t["source_h"]
        )

        return cx, cy

    def _canvas_rectangle(self, rect):

        x, y, w, h = rect

        x1, y1 = self._to_canvas(x, y)

        x2, y2 = self._to_canvas(
            x + w,
            y + h
        )

        return x1, y1, x2, y2

    # ==========================================
    # RESIZE HANDLES
    # ==========================================

    def _handles(self, rect):

        x1, y1, x2, y2 = (
            self._canvas_rectangle(rect)
        )

        mx = (x1 + x2) / 2
        my = (y1 + y2) / 2

        return {
            "nw": (x1, y1),
            "n": (mx, y1),
            "ne": (x2, y1),
            "e": (x2, my),
            "se": (x2, y2),
            "s": (mx, y2),
            "sw": (x1, y2),
            "w": (x1, my),
        }

    def _hit_handle(self, cx, cy):

        if self.selected is None:
            return None

        rect = self.masks[self.selected]

        for name, (hx, hy) in (
            self._handles(rect).items()
        ):

            if (
                abs(cx - hx) <= 8
                and abs(cy - hy) <= 8
            ):

                return name

        return None

    def _hit_mask(self, x, y):

        for index in reversed(
            range(len(self.masks))
        ):

            mx, my, w, h = self.masks[index]

            if (
                mx <= x < mx + w
                and
                my <= y < my + h
            ):

                return index

        return None

    # ==========================================
    # MOUSE EVENTS
    # ==========================================

    def _mouse_down(self, event):

        if self.preview:
            return

        if self.editor.source is None:
            return

        self.editor._pause()

        self.canvas.focus_set()

        cx = self.canvas.canvasx(event.x)
        cy = self.canvas.canvasy(event.y)

        point = self._to_source(cx, cy)

        if point is None:
            return

        x, y = point

        if self.mode == "add":

            self.drag = {
                "type": "create",
                "start": (x, y),
            }

            self.draft = (x, y, 0, 0)

            self.draw()
            return

        handle = self._hit_handle(cx, cy)

        if handle is not None:

            self.drag = {
                "type": "resize",
                "index": self.selected,
                "handle": handle,
                "original": tuple(
                    self.masks[self.selected]
                ),
            }

            return

        index = self._hit_mask(x, y)

        self.selected = index

        if index is not None:

            self.drag = {
                "type": "move",
                "index": index,
                "start": (x, y),
                "original": tuple(
                    self.masks[index]
                ),
            }

            self.canvas.configure(
                cursor="fleur"
            )

        self._refresh_count()
        self.draw()

    def _mouse_move(self, event):

        if self.drag is None:
            return

        cx = self.canvas.canvasx(event.x)
        cy = self.canvas.canvasy(event.y)

        point = self._to_source(
            cx, cy, clamp=True
        )

        if point is None:
            return

        x, y = point

        drag_type = self.drag["type"]

        if drag_type == "create":

            sx, sy = self.drag["start"]

            self.draft = (
                min(sx, x),
                min(sy, y),
                abs(x - sx),
                abs(y - sy),
            )

        elif drag_type == "move":

            sx, sy = self.drag["start"]

            ox, oy, w, h = (
                self.drag["original"]
            )

            nx = ox + x - sx
            ny = oy + y - sy

            nx = max(
                0,
                min(
                    self.transform["source_w"] - w,
                    nx
                )
            )

            ny = max(
                0,
                min(
                    self.transform["source_h"] - h,
                    ny
                )
            )

            self.masks[
                self.drag["index"]
            ] = (nx, ny, w, h)

        elif drag_type == "resize":

            self._resize_mask(x, y)

        self._refresh_count()
        self.draw()

    def _resize_mask(self, x, y):

        ox, oy, w, h = (
            self.drag["original"]
        )

        left = ox
        top = oy
        right = ox + w
        bottom = oy + h

        handle = self.drag["handle"]

        if "w" in handle:

            left = min(
                right - 1,
                max(0, x)
            )

        if "e" in handle:

            right = max(
                left + 1,
                min(
                    self.transform["source_w"],
                    x
                )
            )

        if "n" in handle:

            top = min(
                bottom - 1,
                max(0, y)
            )

        if "s" in handle:

            bottom = max(
                top + 1,
                min(
                    self.transform["source_h"],
                    y
                )
            )

        self.masks[
            self.drag["index"]
        ] = (
            left,
            top,
            right - left,
            bottom - top,
        )

    def _mouse_up(self, event):

        if self.drag is None:
            return

        self._mouse_move(event)

        if self.drag["type"] == "create":

            if self.draft is not None:

                x, y, w, h = self.draft

                if w >= 2 and h >= 2:

                    self.masks.append(
                        (x, y, w, h)
                    )

                    self.selected = (
                        len(self.masks) - 1
                    )

                    self.mode = "select"

                    self._status(
                        "Mascara creada correctamente."
                    )

        self.drag = None
        self.draft = None

        self.canvas.configure(
            cursor=(
                "crosshair"
                if self.mode == "add"
                else "arrow"
            )
        )

        self._refresh_count()
        self.draw()

    # ==========================================
    # DRAWING
    # ==========================================

    def draw(self):

        self.canvas.delete("sweep_masks")

        if self.transform is None:
            return

        for index, rect in enumerate(
            self.masks
        ):

            x1, y1, x2, y2 = (
                self._canvas_rectangle(rect)
            )

            selected = (
                index == self.selected
            )

            color = (
                self.SELECTED_COLOR
                if selected
                else self.NORMAL_COLOR
            )

            self.canvas.create_rectangle(
                x1, y1, x2, y2,
                fill="#000000",
                outline=(
                    ""
                    if self.preview
                    else color
                ),
                width=0 if self.preview else 2,
                tags=("sweep_masks",)
            )

            if not self.preview:

                self.canvas.create_text(
                    (x1 + x2) / 2,
                    (y1 + y2) / 2,
                    text=f"M{index + 1}",
                    fill=color,
                    font=("Arial", 10, "bold"),
                    tags=("sweep_masks",)
                )

        if (
            not self.preview
            and self.selected is not None
        ):

            rect = self.masks[self.selected]

            for hx, hy in (
                self._handles(rect).values()
            ):

                size = self.HANDLE_SIZE

                self.canvas.create_rectangle(
                    hx - size,
                    hy - size,
                    hx + size,
                    hy + size,
                    fill=self.SELECTED_COLOR,
                    outline="#000000",
                    width=1,
                    tags=("sweep_masks",)
                )

        if self.draft is not None:

            x1, y1, x2, y2 = (
                self._canvas_rectangle(
                    self.draft
                )
            )

            self.canvas.create_rectangle(
                x1, y1, x2, y2,
                fill="#000000",
                outline=self.SELECTED_COLOR,
                width=2,
                dash=(5, 3),
                tags=("sweep_masks",)
            )
