import cv2
import numpy as np


def select_square_roi(frame, initial_roi=None):
    """
    Select a variable square ROI in native pixel coordinates.
    Returns (x, y, width, height), or None if cancelled.
    """

    if frame is None or frame.size == 0:
        raise ValueError("Invalid input frame")

    h, w = frame.shape[:2]

    if frame.ndim == 2:
        preview = cv2.cvtColor(frame, cv2.COLOR_GRAY2BGR)
    else:
        preview = frame.copy()

    if preview.dtype != np.uint8:
        preview = cv2.normalize(
            preview, None, 0, 255, cv2.NORM_MINMAX
        ).astype(np.uint8)

    scale = min(1.0, 1200 / w, 800 / h)

    dw = max(1, round(w * scale))
    dh = max(1, round(h * scale))

    base = cv2.resize(
        preview, (dw, dh),
        interpolation=cv2.INTER_AREA
    )

    side = min(w, h)
    minimum = min(32, side)

    state = {
        "x": (w - side) // 2,
        "y": (h - side) // 2,
        "s": side,
        "drag": None,
        "start": None
    }

    if initial_roi is not None:
        x, y, rw, rh = initial_roi
        state.update(x=x, y=y, s=min(rw, rh))

    window = "Cube Simulator - Square ROI"

    def clamp():
        state["s"] = max(
            minimum, min(side, int(state["s"]))
        )
        state["x"] = max(
            0, min(w - state["s"], int(state["x"]))
        )
        state["y"] = max(
            0, min(h - state["s"], int(state["y"]))
        )

    def resize_center(delta):
        cx = state["x"] + state["s"] / 2
        cy = state["y"] + state["s"] / 2

        ns = max(
            minimum, min(side, state["s"] + delta)
        )

        state["s"] = ns
        state["x"] = round(cx - ns / 2)
        state["y"] = round(cy - ns / 2)
        clamp()

    def mouse(event, mx, my, flags, param):
        px = mx / scale
        py = my / scale

        x = state["x"]
        y = state["y"]
        s = state["s"]

        corners = [
            (x, y, -1, -1),
            (x + s, y, 1, -1),
            (x, y + s, -1, 1),
            (x + s, y + s, 1, 1)
        ]

        if event == cv2.EVENT_LBUTTONDOWN:
            state["drag"] = None

            for cx, cy, sx, sy in corners:
                if abs(px-cx)*scale <= 12 and \
                   abs(py-cy)*scale <= 12:

                    ax = x + s if sx < 0 else x
                    ay = y + s if sy < 0 else y

                    state["drag"] = "resize"
                    state["start"] = (ax, ay, sx, sy)
                    return

            if x <= px <= x+s and y <= py <= y+s:
                state["drag"] = "move"
                state["start"] = (px-x, py-y)

        elif event == cv2.EVENT_MOUSEMOVE:
            if state["drag"] == "move":
                ox, oy = state["start"]
                state["x"] = round(px-ox)
                state["y"] = round(py-oy)
                clamp()

            elif state["drag"] == "resize":
                ax, ay, sx, sy = state["start"]

                ns = round(max(
                    (px-ax)*sx,
                    (py-ay)*sy
                ))

                max_x = w-ax if sx > 0 else ax
                max_y = h-ay if sy > 0 else ay

                ns = max(
                    minimum, min(ns, max_x, max_y)
                )

                state["s"] = ns
                state["x"] = ax if sx > 0 else ax-ns
                state["y"] = ay if sy > 0 else ay-ns
                clamp()

        elif event == cv2.EVENT_LBUTTONUP:
            state["drag"] = None

        elif event == cv2.EVENT_MOUSEWHEEL:
            resize_center(10 if flags > 0 else -10)

    clamp()

    cv2.namedWindow(window, cv2.WINDOW_AUTOSIZE)
    cv2.setMouseCallback(window, mouse)

    try:
        while True:
            x = state["x"]
            y = state["y"]
            s = state["s"]

            x1 = round(x * scale)
            y1 = round(y * scale)
            x2 = round((x+s) * scale)
            y2 = round((y+s) * scale)

            display = (base * 0.35).astype(np.uint8)
            display[y1:y2, x1:x2] = base[y1:y2, x1:x2]

            green = (80, 255, 80)

            cv2.rectangle(
                display, (x1, y1), (x2, y2), green, 2
            )

            cx = (x1+x2)//2
            cy = (y1+y2)//2

            cv2.line(
                display, (cx, y1), (cx, y2), green, 1
            )
            cv2.line(
                display, (x1, cy), (x2, cy), green, 1
            )

            for px, py in [
                (x1,y1), (x2,y1),
                (x1,y2), (x2,y2)
            ]:
                cv2.rectangle(
                    display,
                    (px-5,py-5),
                    (px+5,py+5),
                    green, -1
                )

            cv2.putText(
                display,
                f"ROI: {s} x {s} px | X:{x} Y:{y}",
                (10, 25),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.6, green, 2
            )

            cv2.putText(
                display,
                "ENTER: Confirm | ESC: Cancel",
                (10, dh-12),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.5, green, 1
            )

            cv2.imshow(window, display)

            key = cv2.waitKeyEx(20)

            if key in (10, 13):
                return (x, y, s, s)

            if key == 27:
                return None

            if key == 2424832:
                state["x"] -= 1
            elif key == 2555904:
                state["x"] += 1
            elif key == 2490368:
                state["y"] -= 1
            elif key == 2621440:
                state["y"] += 1
            elif key in (43, 61):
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
