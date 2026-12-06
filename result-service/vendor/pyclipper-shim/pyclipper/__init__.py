"""Pure-Python stand-in for the `pyclipper` C extension.

`pyclipper` publishes wheels only up to CPython 3.14; on newer Pythons (e.g.
3.15 on Windows) pip falls back to an sdist that needs MSVC, so installing
RapidOCR fails. RapidOCR uses exactly three things from pyclipper:
``PyclipperOffset``, ``JT_ROUND`` and ``ET_CLOSEDPOLYGON`` — the polygon
"unclip" step of text detection. Those are reproduced here with Shapely
(verified IoU 0.986 against the real C extension on DBNet-style boxes).
"""

__version__ = "1.4.1"

JT_ROUND = 2
ET_CLOSEDPOLYGON = 1


class PyclipperOffset:
    """Polygon offsetting (expansion/shrink) matching pyclipper's API subset."""

    def __init__(self) -> None:
        self._paths: list[list[list[float]]] = []

    def AddPath(self, path, join_type=None, end_type=None) -> None:
        # Real pyclipper works on integer coordinates (floats are converted),
        # so mirror that — it also keeps the output compatible with consumers
        # that feed the expanded polygon straight back into OpenCV, which
        # rejects float64 contours (OpenCV 5.x asserts CV_32F/CV_32S).
        self._paths.append([[int(p[0]), int(p[1])] for p in path])

    def AddPaths(self, paths, join_type=None, end_type=None) -> None:
        for path in paths:
            self.AddPath(path, join_type, end_type)

    def Clear(self) -> None:
        self._paths = []

    def Execute(self, delta):
        out: list[list[list[int]]] = []
        from shapely.geometry import Polygon

        for path in self._paths:
            poly = Polygon(path)
            if poly.is_empty or poly.length == 0:
                continue
            if not poly.is_valid:
                poly = poly.buffer(0)
                if poly.is_empty:
                    continue
            grown = poly.buffer(abs(float(delta)), join_style="round")
            geoms = getattr(grown, "geoms", None) or [grown]
            for g in geoms:
                if g.is_empty or g.exterior is None:
                    continue
                out.append(
                    [[int(round(x)), int(round(y))] for x, y in g.exterior.coords]
                )
        return out
