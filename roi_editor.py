import cv2
import numpy as np


def select_square_roi(frame, initial_roi=None):

    if frame is None or frame.size == 0:
        raise ValueError("Invalid input frame")

    H, W = frame.shape[:2]

    preview = frame.copy()

    if preview.dtype != np.uint8:
        preview = cv2.normalize(
            preview, None, 0, 255, cv2.NORM_MINMAX
        ).astype(np.uint8)

    if preview.ndim == 2:
        preview = cv2.cvtColor(
            preview, cv2.COLOR_GRAY2BGR
        )

    scale = min(1.0, 1200 / W, 800 / H)

    dw = max(1, round(W * scale))
    dh = max(1, round(H * scale))

    sx = dw / W
    sy = dh / H

    base = cv2.resize(
        preview, (dw, dh),
        interpolation=cv2.INTER_AREA
    )

    side = min(W, H)
    minimum = min(32, side)

    state = {
        "x": (W-side)//2,
        "y": (H-side)//2,
        "w": side,
        "h": side,
        "mode": "SQUARE",
        "drag": None,
        "start": None
    }

    if initial_roi is not None:
        x, y, w, h = initial_roi
        state.update(
            x=x, y=y, w=w, h=h,
            mode="SQUARE" if w == h else "RECTANGLE"
        )

    window = "Cube Simulator - ROI Editor"

    def clamp():
        state["w"] = max(
            minimum, min(W, int(state["w"]))
        )
        state["h"] = max(
            minimum, min(H, int(state["h"]))
        )

        if state["mode"] == "SQUARE":
            s = min(state["w"], state["h"])
            state["w"] = s
            state["h"] = s

        state["x"] = max(
            0, min(W-state["w"], int(state["x"]))
        )
        state["y"] = max(
            0, min(H-state["h"], int(state["y"]))
        )

    def resize_center(delta):
        x, y = state["x"], state["y"]
        w, h = state["w"], state["h"]

        cx = x + w/2
        cy = y + h/2

        factor = (max(w, h)+delta)/max(w, h)

        nw = max(minimum, round(w*factor))
        nh = max(minimum, round(h*factor))

        state["w"] = nw
        state["h"] = nh
        state["x"] = round(cx-nw/2)
        state["y"] = round(cy-nh/2)

        clamp()

    def toggle_mode():
        if state["mode"] == "SQUARE":
            state["mode"] = "RECTANGLE"
        else:
            cx = state["x"] + state["w"]/2
            cy = state["y"] + state["h"]/2

            s = min(
                max(state["w"], state["h"]),
                W, H
            )

            state.update(
                mode="SQUARE",
                w=s, h=s,
                x=round(cx-s/2),
                y=round(cy-s/2)
            )

        clamp()

    def mouse(event, mx, my, flags, param):

        px = mx/sx
        py = my/sy

        x, y = state["x"], state["y"]
        w, h = state["w"], state["h"]

        handles = [
            (x, y, -1, -1),
            (x+w, y, 1, -1),
            (x, y+h, -1, 1),
            (x+w, y+h, 1, 1)
        ]

        if state["mode"] == "RECTANGLE":
            handles += [
                (x, y+h/2, -1, 0),
                (x+w, y+h/2, 1, 0),
                (x+w/2, y, 0, -1),
                (x+w/2, y+h, 0, 1)
            ]

        if event == cv2.EVENT_LBUTTONDOWN:

            state["drag"] = None

            for hx, hy, dx, dy in handles:

                if abs(px-hx)*sx <= 12 and \
                   abs(py-hy)*sy <= 12:

                    state["drag"] = "resize"
                    state["start"] = (
                        x, y, w, h, dx, dy
                    )
                    return

            if x <= px <= x+w and y <= py <= y+h:
                state["drag"] = "move"
                state["start"] = (px-x, py-y)

        elif event == cv2.EVENT_MOUSEMOVE:

            if state["drag"] == "move":
                ox, oy = state["start"]

                state["x"] = round(px-ox)
                state["y"] = round(py-oy)

            elif state["drag"] == "resize":

                ox, oy, ow, oh, dx, dy = state["start"]

                if state["mode"] == "SQUARE":

                    ax = ox+ow if dx < 0 else ox
                    ay = oy+oh if dy < 0 else oy

                    s = round(max(
                        (px-ax)*dx,
                        (py-ay)*dy
                    ))

                    limit_x = W-ax if dx > 0 else ax
                    limit_y = H-ay if dy > 0 else ay

                    s = max(
                        minimum,
                        min(s, limit_x, limit_y)
                    )

                    state.update(
                        x=ax if dx > 0 else ax-s,
                        y=ay if dy > 0 else ay-s,
                        w=s, h=s
                    )

                else:

                    left, top = ox, oy
                    right, bottom = ox+ow, oy+oh

                    if dx < 0:
                        left = max(
                            0, min(round(px), right-minimum)
                        )

                    elif dx > 0:
                        right = min(
                            W, max(round(px), left+minimum)
                        )

                    if dy < 0:
                        top = max(
                            0, min(round(py), bottom-minimum)
                        )

                    elif dy > 0:
                        bottom = min(
                            H, max(round(py), top+minimum)
                        )

                    state.update(
                        x=left,
                        y=top,
                        w=right-left,
                        h=bottom-top
                    )

            clamp()

        elif event == cv2.EVENT_LBUTTONUP:
            state["drag"] = None

        elif event == cv2.EVENT_MOUSEWHEEL:
            delta = (flags >> 16) & 0xffff

            if delta >= 32768:
                delta -= 65536

            if delta:
                resize_center(10 if delta > 0 else -10)

    clamp()

    cv2.namedWindow(window, cv2.WINDOW_AUTOSIZE)
    cv2.setMouseCallback(window, mouse)

    try:

        while True:

            x, y = state["x"], state["y"]
            w, h = state["w"], state["h"]

            x1 = round(x*sx)
            y1 = round(y*sy)
            x2 = round((x+w)*sx)
            y2 = round((y+h)*sy)

            display = (base*0.35).astype(np.uint8)

            display[y1:y2, x1:x2] = \
                base[y1:y2, x1:x2]

            color = (80,255,80) if \
                state["mode"] == "SQUARE" else \
                (0,220,255)

            cv2.rectangle(
                display, (x1,y1), (x2,y2),
                color, 2
            )

            cx = (x1+x2)//2
            cy = (y1+y2)//2

            cv2.line(
                display, (cx,y1), (cx,y2), color, 1
            )

            cv2.line(
                display, (x1,cy), (x2,cy), color, 1
            )

            handles = [
                (x1,y1), (x2,y1),
                (x1,y2), (x2,y2)
            ]

            if state["mode"] == "RECTANGLE":
                handles += [
                    (x1,cy), (x2,cy),
                    (cx,y1), (cx,y2)
                ]

            for hx, hy in handles:
                cv2.rectangle(
                    display,
                    (hx-5,hy-5),
                    (hx+5,hy+5),
                    color, -1
                )

            cv2.putText(
                display,
                f'{state["mode"]} | {w} x {h} px | X:{x} Y:{y}',
                (10,25),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.6, color, 2
            )

            cv2.putText(
                display,
                "R: Change mode | ENTER: Confirm | ESC: Cancel",
                (10,dh-12),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.5, color, 1
            )

            cv2.imshow(window, display)

            key = cv2.waitKeyEx(20)

            if key in (10,13):
                return (
                    state["x"], state["y"],
                    state["w"], state["h"]
                )

            if key == 27:
                return None

            if key in (ord("r"), ord("R")):
                toggle_mode()

            elif key == 2424832:
                state["x"] -= 1

            elif key == 2555904:
                state["x"] += 1

            elif key == 2490368:
                state["y"] -= 1

            elif key == 2621440:
                state["y"] += 1

            elif key in (43,61):
                resize_center(1)

            elif key == 45:
                resize_center(-1)

            clamp()

            if cv2.getWindowProperty(
                window, cv2.WND_PROP_VISIBLE
            ) < 1:
                return None

    finally:

        try:
            cv2.destroyWindow(window)
        except cv2.error:
            pass
