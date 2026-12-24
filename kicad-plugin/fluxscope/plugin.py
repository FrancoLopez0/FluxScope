"""Native KiCad interface for the FluxScope local solver."""
import json
import math
import os
from collections import Counter, defaultdict
from pathlib import Path
import secrets
import subprocess
import threading
import urllib.error
import urllib.parse
import urllib.request

import pcbnew
import wx

try:
    from . import coupling
except ImportError:  # Standalone module loading in tests.
    import importlib.util
    _spec = importlib.util.spec_from_file_location("fluxscope_coupling", Path(__file__).with_name("coupling.py"))
    coupling = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(coupling)


def _quote(value):
    return json.dumps(str(value), ensure_ascii=False)


def _point(value):
    return (value.x / 1_000_000.0, value.y / 1_000_000.0)


def _xy(point):
    return f"{point[0]:.6f} {point[1]:.6f}"


def _layers(board):
    ids = list(board.GetEnabledLayers().CuStack())
    names = ["F.Cu"] + [f"In{i}.Cu" for i in range(1, len(ids) - 1)] + ["B.Cu"]
    return dict(zip(ids, names))


def selected_track(board):
    if board is None:
        raise ValueError("Open a PCB in the board editor first.")
    selected = [track for track in board.GetTracks() if track.IsSelected()]
    if len(selected) != 1 or selected[0].GetClass() != "PCB_TRACK":
        raise ValueError("Select exactly one straight copper track segment.")
    track = selected[0]
    start, end = _point(track.GetStart()), _point(track.GetEnd())
    if start == end or not track.GetNetname():
        raise ValueError("Select a nonzero track assigned to a net.")
    return track


def _identity(item):
    try:
        return str(item.m_Uuid.AsString())
    except (AttributeError, RuntimeError):
        return ""


def _connected_route(board, seed, layers, whole):
    """Follow an unbranched same-layer chain through actual pads and vias."""
    net = str(seed.GetNetname())
    tracks = [t for t in board.GetTracks() if str(t.GetNetname()) == net]
    pads = [p for p in board.GetPads() if str(p.GetNetname()) == net]
    vias = [t for t in tracks if t.GetClass() == "PCB_VIA"]
    edges, incident = {}, defaultdict(list)

    def node(position, layer_id):
        # Real pad/via copper can join endpoints whose coordinates differ.
        for pad in pads:
            if pad.IsOnLayer(layer_id) and pad.HitTest(position, 0):
                return ("pad", _identity(pad))
        for via in vias:
            if (via.IsOnLayer(layer_id)
                    and math.dist(_point(position), _point(via.GetPosition()))
                    <= via.GetWidth(layer_id) / 2_000_000):
                return ("via", _identity(via))
        return ("xy", int(layer_id), position.x, position.y)

    for track in tracks:
        kind = track.GetClass()
        if kind not in ("PCB_TRACK", "PCB_ARC"):
            continue
        ident = _identity(track)
        a, b, layer_id = track.GetStart(), track.GetEnd(), track.GetLayer()
        na, nb = node(a, layer_id), node(b, layer_id)
        edges[ident] = (track, na, nb)
        incident[na].append(ident)
        if nb != na:
            incident[nb].append(ident)
    seed_id = _identity(seed)
    if seed_id not in edges:
        raise ValueError("The selected track has no stable KiCad identity.")

    connected, todo = set(), [seed_id]
    while todo:
        ident = todo.pop()
        if ident in connected:
            continue
        connected.add(ident)
        _, a, b = edges[ident]
        todo.extend(i for n in (a, b) for i in incident[n] if i not in connected)

    sequence = [(seed_id, False)]
    seen = {seed_id}
    limits = set()
    if whole:
        for side in (0, 1):
            node_at = edges[seed_id][1 + side]
            while True:
                candidates = [i for i in incident[node_at]
                              if edges[i][1] != edges[i][2]]
                if len(candidates) != 2:
                    if len(candidates) > 2:
                        limits.add("branch")
                    break
                other = next((i for i in candidates if i not in seen), None)
                if other is None:
                    break
                track, a, b = edges[other]
                if track.GetLayer() != seed.GetLayer():
                    limits.add("layer transition")
                    break
                if track.GetClass() != "PCB_TRACK":
                    limits.add("curved track")
                    break
                # Right extensions leave node_at; left extensions arrive at it.
                reverse = (b == node_at) if side else (a == node_at)
                if side:
                    sequence.append((other, reverse))
                else:
                    sequence.insert(0, (other, reverse))
                seen.add(other)
                node_at = a if b == node_at else b
    points = []
    for ident, reverse in sequence:
        track = edges[ident][0]
        a, b = _point(track.GetStart()), _point(track.GetEnd())
        if reverse:
            a, b = b, a
        if not points or points[-1] != a:
            points.append(a)  # Direct chord inside a shared pad or via.
        if points[-1] != b:
            points.append(b)
    if whole and len(connected) > len(seen):
        limits.add("additional connected copper")
    return points, seen, connected, limits, len(sequence)


def _board_context(board, layers, modeled, connected, seed_id):
    """Copy display geometry only. Neighbor currents are never sent to Rust."""
    result = []
    for track in board.GetTracks():
        kind, ident = track.GetClass(), _identity(track)
        if kind == "PCB_VIA":
            points = [_point(track.GetPosition())]
            layer = "Via"
        elif kind in ("PCB_TRACK", "PCB_ARC"):
            points = [_point(track.GetStart())]
            if kind == "PCB_ARC":
                points = _arc_points(points[0], _point(track.GetMid()), _point(track.GetEnd()))
            else:
                points.append(_point(track.GetEnd()))
            layer = layers.get(track.GetLayer(), "")
        else:
            continue
        width = track.GetWidth(track.TopLayer()) if kind == "PCB_VIA" else track.GetWidth()
        result.append({"kind": "via" if kind == "PCB_VIA" else "track",
                       "points": points, "width": width / 1_000_000,
                       "layer": layer, "net": str(track.GetNetname()), "modeled": ident in modeled,
                       "connected": ident in connected, "seed": ident == seed_id})
    for pad in board.GetPads():
        box = pad.GetBoundingBox()
        result.append({"kind": "pad", "points": [_point(pad.GetPosition())],
                       "size": [box.GetWidth() / 1_000_000, box.GetHeight() / 1_000_000],
                       "layer": "Pad", "width": 0, "modeled": False,
                       "connected": False, "seed": False})
    return result


def _polygon_points(polyset):
    """Preserve KiCad's fractured contours and explicit holes for odd-even fill."""
    polygons = []
    for i in range(polyset.OutlineCount()):
        outer = polyset.COutline(i)
        ring = [_point(outer.CPoint(j)) for j in range(outer.PointCount())]
        if len(ring) < 3:
            continue
        contour = [ring[0]]
        for k in range(polyset.HoleCount(i)):
            hole = polyset.CHole(i, k)
            points = [_point(hole.CPoint(j)) for j in range(hole.PointCount())]
            if len(points) >= 3:
                contour.extend(points + [points[0], ring[0]])
        contour.extend(ring[1:])
        polygons.append(contour)
    return polygons


def _slot(center, size, angle):
    """A rotated capsule matching an oblong drill, in board coordinates."""
    if min(size) <= 0:
        return []
    w, h = size
    radius = min(w, h)/2
    half = abs(w-h)/2
    theta = math.radians(-angle + (90 if h > w else 0))
    cs, sn = math.cos(theta), math.sin(theta)
    points = []
    for side in (1, -1):
        for i in range(17):
            t = (-math.pi/2 if side == 1 else math.pi/2) + math.pi*i/16
            x, y = side*half + radius*math.cos(t), radius*math.sin(t)
            points.append((center[0]+cs*x-sn*y, center[1]+sn*x+cs*y))
    return points


def _arc_points(a, m, b):
    """Tessellate the circular arc through three board-space points."""
    ax, ay = a
    mx, my = m
    bx, by = b
    det = 2*(ax*(my-by)+mx*(by-ay)+bx*(ay-my))
    if abs(det) < 1e-10:
        return [a, m, b]
    aa, mm, bb = ax*ax+ay*ay, mx*mx+my*my, bx*bx+by*by
    cx = (aa*(my-by)+mm*(by-ay)+bb*(ay-my))/det
    cy = (aa*(bx-mx)+mm*(ax-bx)+bb*(mx-ax))/det
    start, mid, end = (math.atan2(y-cy, x-cx) for x, y in (a, m, b))
    sweep = (end-start) % (2*math.pi)
    if (mid-start) % (2*math.pi) > sweep:
        sweep -= 2*math.pi
    radius = math.hypot(ax-cx, ay-cy)
    count = max(2, min(512, math.ceil(abs(sweep)*radius/0.15)))
    return [a] + [(cx+radius*math.cos(start+sweep*i/count),
                   cy+radius*math.sin(start+sweep*i/count)) for i in range(1, count)] + [b]


def _copper_objects(board, layers):
    """Actual layer shapes and holes, copied on the KiCad GUI thread."""
    shapes, holes = [], []
    for t in board.GetTracks():
        kind = t.GetClass()
        if kind == "PCB_VIA":
            pos = _point(t.GetPosition())
            drill = t.GetDrillValue()/1_000_000
            if drill > 0:
                holes.append(([name for lid, name in layers.items() if t.IsOnLayer(lid)],
                              _slot(pos, (drill, drill), 0)))
            for lid, name in layers.items():
                if t.IsOnLayer(lid) and t.FlashLayer(lid):
                    width = t.GetWidth(lid)/1_000_000
                    shapes.append((name, _slot(pos, (width, width), 0)))
        elif kind in ("PCB_TRACK", "PCB_ARC") and t.GetLayer() in layers:
            # Track centerlines retain their true width in the copper renderer.
            pts = [_point(t.GetStart())]
            if kind == "PCB_ARC":
                pts = _arc_points(pts[0], _point(t.GetMid()), _point(t.GetEnd()))
            else:
                pts.append(_point(t.GetEnd()))
            shapes.append((layers[t.GetLayer()], (pts, t.GetWidth()/1_000_000)))
    for pad in board.GetPads():
        pos = _point(pad.GetPosition())
        drill = pad.GetDrillSize()
        size = (drill.x/1_000_000, drill.y/1_000_000)
        if min(size) > 0:
            holes.append((list(layers.values()), _slot(pos, size, pad.GetOrientationDegrees())))
        if pad.GetAttribute() == pcbnew.PAD_ATTRIB_NPTH:
            continue
        for lid, name in layers.items():
            if pad.IsOnLayer(lid) and pad.FlashLayer(lid):
                for polygon in _polygon_points(pad.GetEffectivePolygon(lid)):
                    shapes.append((name, polygon))
    return shapes, holes


def snapshot(board, whole=True):
    """Copy the selected route, display context and filled zones into memory."""
    track = selected_track(board)
    layers = _layers(board)
    layer = layers.get(track.GetLayer())
    if not layer:
        raise ValueError("The selected track is not on an enabled copper layer.")
    start, end = _point(track.GetStart()), _point(track.GetEnd())
    identity = _identity(track)
    net = str(track.GetNetname())
    thickness = board.GetDesignSettings().GetBoardThickness() / 1_000_000.0
    names = list(layers.values())
    layer_defs = " ".join(f"({i} {_quote(name)} signal)" for i, name in enumerate(names))
    route, modeled, connected, limits, count = _connected_route(board, track, layers, whole)
    parts = [f"(kicad_pcb (general (thickness {thickness:.6f})) (layers {layer_defs})"]
    for a, b in zip(route, route[1:]):
        if a != b:
            parts.append(f"(segment (start {_xy(a)}) (end {_xy(b)}) "
                         f"(layer {_quote(layer)}) (net {_quote(net)}))")
    grouped = {}
    stale = False
    for zone in board.Zones():
        if zone.GetNetCode() <= 0 or zone.GetIsRuleArea():
            continue
        stale = stale or zone.NeedRefill()
        for layer_id in zone.GetLayerSet().CuStack():
            if layer_id not in layers or not zone.HasFilledPolysForLayer(layer_id):
                continue
            polygons = _polygon_points(zone.GetFilledPolysList(layer_id))
            grouped.setdefault((str(zone.GetNetname()), layers[layer_id]), []).extend(polygons)
    for (zone_net, zone_layer), polygons in sorted(grouped.items()):
        fills = []
        for polygon in polygons:
            points = "".join(f"(xy {_xy(p)})" for p in polygon)
            fills.append(f"(filled_polygon (layer {_quote(zone_layer)}) (pts {points}))")
        parts.append(f"(zone (net {_quote(zone_net)}) (layer {_quote(zone_layer)}) {''.join(fills)})")
    parts.append(")")
    data = "".join(parts).encode("utf-8")
    if len(data) > 15_000_000:
        raise ValueError("Filled copper geometry exceeds the local solver's 15 MB limit.")
    shapes, holes = _copper_objects(board, layers)
    return {
        "data": data, "uuid": identity, "net": net, "layer": layer,
        "start": start, "end": end, "layers": names, "thickness": thickness,
        "track_width": track.GetWidth() / 1_000_000,
        "stale": stale, "route_points": route, "route_count": count,
        "route_limits": sorted(limits), "whole": whole,
        "context": _board_context(board, layers, modeled, connected, identity),
        "copper_zones": [(layer_name, polygons) for (_, layer_name), polygons in grouped.items()],
        "copper_shapes": shapes, "copper_holes": holes,
    }


class Backend:
    """An authenticated, loopback-only solver process tied to this window."""
    def __init__(self, executable=None):
        executable = Path(executable) if executable else Path(__file__).with_name("fluxscope.exe")
        if not executable.is_file():
            raise RuntimeError("The bundled fluxscope.exe is missing. Reinstall the complete plugin.")
        self.token = secrets.token_hex(32)
        self.process = subprocess.Popen(
            [str(executable), "--plugin-session"], stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        try:
            self.process.stdin.write((self.token + "\n").encode("ascii"))
            self.process.stdin.flush()
            greeting = self.process.stdout.readline().decode("ascii").strip().split()
            if len(greeting) != 2 or greeting[0] != "PORT":
                raise RuntimeError("The local solver could not start.")
            self.port = int(greeting[1])
        except Exception:
            self.close()
            raise
        # Never send board geometry through a configured HTTP proxy.
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def request(self, route, data, **params):
        query = urllib.parse.urlencode(params)
        url = f"http://127.0.0.1:{self.port}{route}" + (f"?{query}" if query else "")
        request = urllib.request.Request(
            url, data=data, method="POST",
            headers={"Content-Type": "text/plain; charset=utf-8",
                     "X-FluxScope-Token": self.token},
        )
        try:
            with self.opener.open(request, timeout=90) as response:
                return json.load(response)
        except urllib.error.HTTPError as error:
            try:
                message = json.loads(error.read().decode("utf-8")).get("error", str(error))
            except (ValueError, UnicodeError):
                message = str(error)
            raise RuntimeError(message) from error

    def close(self):
        process = getattr(self, "process", None)
        if not process:
            return
        if process.stdin:
            try:
                process.stdin.close()
            except OSError:
                pass
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            process.terminate()
            process.wait(timeout=2)
        if process.stdout:
            process.stdout.close()
        self.process = None


def verify_selection(selection, geometry):
    """Verify every modeled edge, allowing reversal of the solver path."""
    paths = geometry["paths"]
    if len(paths) != 1:
        raise ValueError("The selected segment could not be isolated.")
    path = paths[0]
    points = path["points"]
    def close(a, b):
        return math.hypot(a[0] - b[0], a[1] - b[1]) <= 0.000002
    expected = selection.get("route_points", [selection["start"], selection["end"]])
    def edges(vertices):
        return Counter(tuple(sorted((tuple(round(v, 6) for v in a),
                                     tuple(round(v, 6) for v in b))))
                       for a, b in zip(vertices, vertices[1:]))
    if (path["net"] != selection["net"] or path["layer"] != selection["layer"]
            or edges(points) != edges(expected)):
        raise ValueError("The solver path does not match the selected route.")


def _inside(point, polygon):
    x, y = point
    hit = False
    previous = polygon[-1]
    for current in polygon:
        if ((current[1] > y) != (previous[1] > y)
                and x < (previous[0] - current[0]) * (y - current[1])
                / (previous[1] - current[1]) + current[0]):
            hit = not hit
        previous = current
    return hit


def layer_rows(selection, geometry):
    """Geometric coverage samples, not a prediction of layer coupling."""
    names = selection["layers"]
    source_index = names.index(selection["layer"])
    rows = []
    for index, layer in enumerate(names):
        depth = abs(index - source_index) * selection["thickness"] / max(1, len(names) - 1)
        planes = [(i, p) for i, p in enumerate(geometry["planes"]) if p["layer"] == layer]
        if not planes:
            rows.append({"layer": layer, "depth": depth, "plane": None, "net": "",
                         "coverage": None, "gaps": None})
        for plane_index, plane in planes:
            bounds = []
            for poly in plane["polygons"]:
                bounds.append((min(p[0] for p in poly), min(p[1] for p in poly),
                               max(p[0] for p in poly), max(p[1] for p in poly), poly))
            samples = []
            route = selection.get("route_points", [selection["start"], selection["end"]])
            lengths = [math.dist(a, b) for a, b in zip(route, route[1:])]
            total = sum(lengths)
            for step in range(41):
                remaining = total * step / 40
                x, y = route[-1]
                for a, b, length in zip(route, route[1:], lengths):
                    if remaining <= length and length:
                        t = remaining / length
                        x, y = a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1])
                        break
                    remaining -= length
                samples.append(any(x0 <= x <= x1 and y0 <= y <= y1 and _inside((x, y), poly)
                                   for x0, y0, x1, y1, poly in bounds))
            gaps = sum(not v and (i == 0 or samples[i - 1]) for i, v in enumerate(samples))
            rows.append({"layer": layer, "depth": depth, "plane": plane_index,
                         "net": plane["net"], "coverage": sum(samples) / len(samples),
                         "gaps": gaps})
    return rows


_COLORS = [(8, 25, 57), (21, 70, 154), (22, 127, 203), (21, 199, 199),
           (141, 227, 153), (243, 228, 92), (248, 147, 57), (231, 67, 64)]


def _color(t):
    value = max(0.0, min(1.0, t)) * (len(_COLORS) - 1)
    index = min(len(_COLORS) - 2, int(value))
    fraction = value - index
    return tuple(round(a + (b - a) * fraction)
                 for a, b in zip(_COLORS[index], _COLORS[index + 1]))


class FieldCanvas(wx.Panel):
    """A local 2D heat map with a coordinate probe."""
    def __init__(self, parent):
        super().__init__(parent, style=wx.BORDER_SIMPLE)
        self.SetBackgroundStyle(wx.BG_STYLE_PAINT)
        self.result = None
        self.selection = None
        self.mode = "density"
        self.bitmap = None
        self.rect = None
        self.values = []
        self.bounds = None
        self.unit = ""
        self.zoom = 1.0
        self.pan = (0, 0)
        self.drag = None
        self.show_context = True
        self.SetMinSize((320, 240))
        self.Bind(wx.EVT_PAINT, self._paint)
        self.Bind(wx.EVT_SIZE, self._resize)
        self.Bind(wx.EVT_MOTION, self._motion)
        self.Bind(wx.EVT_MOUSEWHEEL, self._wheel)
        self.Bind(wx.EVT_LEFT_DOWN, self._down)
        self.Bind(wx.EVT_LEFT_UP, self._up)
        self.Bind(wx.EVT_MOUSE_CAPTURE_LOST, lambda _e: setattr(self, "drag", None))

    def set_result(self, result, selection=None):
        if selection is not self.selection:
            self.fit()
        self.result = result
        self.selection = selection
        self._prepare()

    def set_mode(self, mode):
        self.mode = mode
        self._prepare()

    def fit(self):
        self.zoom, self.pan = 1.0, (0, 0)
        self.Refresh()

    def _down(self, event):
        self.drag = event.GetPosition()
        if not self.HasCapture():
            self.CaptureMouse()

    def _up(self, _event):
        self.drag = None
        if self.HasCapture():
            self.ReleaseMouse()

    def _wheel(self, event):
        if not event.GetWheelDelta():
            return
        old = self.zoom
        self.zoom = max(0.5, min(4.0, old * 1.18 ** (event.GetWheelRotation() / event.GetWheelDelta())))
        ratio = self.zoom / old
        x, y = event.GetPosition()
        width, height = self.GetClientSize()
        self.pan = (x - width / 2 - (x - width / 2 - self.pan[0]) * ratio,
                    y - height / 2 - (y - height / 2 - self.pan[1]) * ratio)
        self.Refresh()

    def _prepare(self):
        self.bitmap = None
        self.values = []
        if self.result:
            result = self.result
            grid = result["density"] if self.mode == "density" else result
            self.values = grid["values"] if self.mode == "density" else result[self.mode]
            self.bounds = grid["bounds"]
            self.unit = "A/m" if self.mode == "density" else "µT"
            self.maximum = (result["densityPeak"] if self.mode == "density" else
                            max(result["forwardPeak"], result.get("combinedPeak") or 0, 1e-9))
            width, height = grid["width"], grid["height"]
            rgb = bytearray()
            maximum = max(self.maximum, 1e-12)
            for value in self.values:
                if value is None:
                    # Some embedded wx builds render alpha/masked bitmaps
                    # incorrectly. Composite missing cells onto the canvas.
                    rgb.extend((9, 20, 34))
                    continue
                if self.mode == "difference":
                    strength = min(1.0, abs(value) / maximum)
                    color = ((round(25 + 30 * strength), round(40 + 150 * strength),
                              round(65 + 180 * strength)) if value < 0 else
                             (round(25 + 225 * strength), round(40 + 90 * strength),
                              round(65 - 20 * strength)))
                else:
                    color = _color(math.log1p(99 * max(0, value) / maximum) / math.log(100))
                rgb.extend(color)
            image = wx.Image(width, height)
            image.SetData(bytes(rgb))
            self.bitmap = image
            self.grid_size = (width, height)
        self.Refresh()

    def _resize(self, event):
        self.Refresh()
        event.Skip()

    def _paint(self, _event):
        dc = wx.AutoBufferedPaintDC(self)
        width, height = self.GetClientSize()
        self.draw(dc, width, height)

    def draw(self, dc, width, height):
        """Draw to a window or memory DC using the same opaque bitmap path."""
        dc.SetBackground(wx.Brush(wx.Colour(9, 20, 34)))
        dc.Clear()
        self.rect = None
        if self.bitmap is None:
            dc.SetTextForeground(wx.Colour(150, 172, 192))
            dc.DrawText("Select a track and calculate to view the field.", 14, 14)
            return
        x0, y0, x1, y1 = self.bounds
        scale = min(max(1, width - 50) / max(x1 - x0, 1e-6),
                    max(1, height - 48) / max(y1 - y0, 1e-6)) * self.zoom
        w, h = max(1, round((x1 - x0) * scale)), max(1, round((y1 - y0) * scale))
        left = round((width - w) / 2 + self.pan[0])
        top = round((height - h) / 2 + self.pan[1])
        self.rect = (left, top, w, h)
        quality = (getattr(wx, "IMAGE_QUALITY_NEAREST", wx.IMAGE_QUALITY_NORMAL)
                   if self.mode == "density" else wx.IMAGE_QUALITY_BILINEAR)
        image = self.bitmap.Scale(w, h, quality)
        dc.DrawBitmap(wx.Bitmap(image), left, top, False)

        def project(point):
            return (round(left + (point[0] - x0) / (x1 - x0) * w),
                    round(top + (point[1] - y0) / (y1 - y0) * h))

        def line(points, color, thickness):
            if len(points) < 2:
                return
            pen = wx.Pen(wx.Colour(*color), max(1, int(round(thickness))))
            pen.SetCap(wx.CAP_ROUND)
            pen.SetJoin(wx.JOIN_ROUND)
            dc.SetPen(pen)
            pixels = [project(p) for p in points]
            for a, b in zip(pixels, pixels[1:]):
                dc.DrawLine(*a, *b)

        # Clip overlays to the field view and the visible client area.
        clip_l, clip_t = max(0, left), max(0, top)
        clip_r, clip_b = min(width, left + w), min(height, top + h)
        clipped = clip_r > clip_l and clip_b > clip_t
        if clipped:
            dc.SetClippingRegion(clip_l, clip_t, clip_r - clip_l, clip_b - clip_t)
        palette = {"F.Cu": (190, 115, 75), "B.Cu": (90, 135, 181),
                   "Via": (169, 150, 105), "Pad": (154, 144, 110)}
        if clipped and self.selection and self.show_context:
            for item in self.selection.get("context", []):
                if item["modeled"]:
                    continue
                points = item["points"]
                xs, ys = zip(*points)
                if (max(xs) < x0 - 2 or min(xs) > x1 + 2
                        or max(ys) < y0 - 2 or min(ys) > y1 + 2):
                    continue
                color = ((222, 164, 75) if item["connected"] else
                         palette.get(item["layer"], (125, 126, 170)))
                if item["kind"] == "track":
                    line(points, (8, 17, 28), item["width"] * scale + 2)
                    line(points, color, item["width"] * scale)
            dc.SetPen(wx.Pen(wx.Colour(8, 17, 28), 1))
            dc.SetBrush(wx.Brush(wx.Colour(*palette["Pad"])))
            for _, shape in self.selection.get("copper_shapes", []):
                if not isinstance(shape, tuple) and len(shape) >= 3:
                    dc.DrawPolygon([wx.Point(*project(p)) for p in shape])
        if clipped and self.selection:
            route = self.selection.get("route_points",
                                       [self.selection["start"], self.selection["end"]])
            route_width = max(4, self.selection.get("track_width", 0) * scale + 1)
            line(route, (8, 17, 28), route_width + 3)
            line(route, (110, 235, 199), route_width)
            line([self.selection["start"], self.selection["end"]], (248, 113, 183), route_width)
            if self.show_context:
                dc.SetPen(wx.TRANSPARENT_PEN)
                dc.SetBrush(wx.Brush(wx.Colour(9, 20, 34)))
                for _, hole in self.selection.get("copper_holes", []):
                    dc.DrawPolygon([wx.Point(*project(p)) for p in hole])
        if clipped:
            dc.DestroyClippingRegion()
        dc.SetPen(wx.Pen(wx.Colour(78, 104, 123), 1))
        dc.DrawLine(left, top, left + w, top)
        dc.DrawLine(left + w, top, left + w, top + h)
        dc.DrawLine(left + w, top + h, left, top + h)
        dc.DrawLine(left, top + h, left, top)

    def _motion(self, event):
        if self.drag is not None:
            position = event.GetPosition()
            self.pan = (self.pan[0] + position.x - self.drag.x,
                        self.pan[1] + position.y - self.drag.y)
            self.drag = position
            self.Refresh()
            return
        if not self.rect or not self.values:
            return
        left, top, width, height = self.rect
        x, y = event.GetPosition()
        u, v = (x - left) / width, (y - top) / height
        if not (0 <= u < 1 and 0 <= v < 1):
            return
        cols, rows = self.grid_size
        value = self.values[min(rows - 1, int(v * rows)) * cols + min(cols - 1, int(u * cols))]
        x0, y0, x1, y1 = self.bounds
        text = "No copper" if value is None else f"{value:.2f} {self.unit}"
        self.GetParent().set_probe(
            f"{x0 + u * (x1 - x0):.2f}, {y0 + v * (y1 - y0):.2f} mm  ·  {text}")


class AnalysisPanel(wx.Panel):
    def __init__(self, parent, frame):
        super().__init__(parent)
        self.frame = frame
        self.mode = wx.Choice(self, choices=["Sheet current | A/m", "Field with return | µT",
                                            "Trace only | µT", "Difference | µT"])
        self.mode.SetSelection(0)
        self.mode.Bind(wx.EVT_CHOICE, self._mode)
        self.canvas = FieldCanvas(self)
        self.legend = wx.StaticText(self, label="Color scale follows the sampled peak.")
        self.route_legend = wx.StaticText(self, label="Mint · route    Pink · seed    Amber · connected    Field extends into air. See Actual copper for metal.")
        self.probe = wx.StaticText(self, label="Move the pointer over the map to inspect values.")
        layout = wx.BoxSizer(wx.VERTICAL)
        self.context = wx.CheckBox(self, label="Context")
        self.context.SetValue(True)
        self.context.Bind(wx.EVT_CHECKBOX, self._context)
        fit = wx.Button(self, label="Fit")
        fit.Bind(wx.EVT_BUTTON, lambda _event: self.canvas.fit())
        toolbar = wx.BoxSizer(wx.HORIZONTAL)
        toolbar.Add(self.mode, 1, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        toolbar.Add(self.context, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        toolbar.Add(fit, 0, wx.ALIGN_CENTER_VERTICAL)
        layout.Add(toolbar, 0, wx.EXPAND | wx.ALL, 8)
        layout.Add(self.canvas, 1, wx.EXPAND | wx.LEFT | wx.RIGHT, 8)
        layout.Add(self.legend, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, 8)
        layout.Add(self.route_legend, 0, wx.EXPAND | wx.LEFT | wx.RIGHT, 8)
        layout.Add(self.probe, 0, wx.EXPAND | wx.ALL, 8)
        self.SetSizer(layout)

    def set_probe(self, text):
        self.probe.SetLabel(text)

    def _mode(self, _event):
        self.update(self.frame.result, self.frame.selection)

    def _context(self, _event):
        self.canvas.show_context = self.context.GetValue()
        self.canvas.Refresh()

    def update(self, result, selection):
        trace_only = bool(result and result.get("status") == "trace-only")
        if result and getattr(self, "_trace_only", False) and not trace_only:
            self.mode.SetSelection(0)
        if result:
            self._trace_only = trace_only
        self.mode.Enable(not trace_only)
        if trace_only:
            self.mode.SetSelection(2)
        mode = ("density", "combined", "forward", "difference")[max(0, self.mode.GetSelection())]
        self.canvas.mode = mode
        self.canvas.set_result(result, selection)
        if not result:
            self.legend.SetLabel("Calculate to display a map.")
        elif trace_only:
            self.legend.SetLabel(f"Field in space · trace only · 0 – {result['forwardPeak']:.2f} µT")
        elif mode == "density":
            self.legend.SetLabel(f"Estimated sheet current |K|  ·  0 – {result['densityPeak']:.2f} A/m  ·  log color")
        else:
            peak = max(result["forwardPeak"], result["combinedPeak"])
            self.legend.SetLabel(
                f"Difference  ·  −{peak:.2f} to +{peak:.2f} µT  ·  blue decreases, orange increases"
                if mode == "difference" else
                f"Field in space  ·  0 – {peak:.2f} µT  ·  shared log color")


class LayersPanel(wx.Panel):
    def __init__(self, parent, frame):
        super().__init__(parent)
        self.frame = frame
        self.rows = []
        self.table = wx.ListCtrl(self, style=wx.LC_REPORT | wx.LC_SINGLE_SEL)
        for i, (name, width) in enumerate((("Layer", 85), ("Zone net", 150),
                                            ("Depth mm", 85), ("Coverage", 90), ("Gaps", 55))):
            self.table.InsertColumn(i, name, width=width)
        self.use = wx.Button(self, label="Use selected reference")
        self.use.Bind(wx.EVT_BUTTON, self._use)
        self.table.Bind(wx.EVT_LIST_ITEM_ACTIVATED, self._use)
        self.details = wx.StaticText(self, label="Refresh the selection to inspect filled copper.")
        layout = wx.BoxSizer(wx.VERTICAL)
        layout.Add(wx.StaticText(self, label="Filled copper relative to the selected track"),
                   0, wx.ALL, 10)
        layout.Add(self.table, 1, wx.EXPAND | wx.LEFT | wx.RIGHT, 10)
        layout.Add(self.details, 0, wx.EXPAND | wx.ALL, 10)
        layout.Add(self.use, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 10)
        self.SetSizer(layout)

    def update(self, rows, selection):
        self.rows = rows
        self.table.DeleteAllItems()
        for row in rows:
            coverage = "—" if row["coverage"] is None else f"{100 * row['coverage']:.0f}%"
            gaps = "—" if row["gaps"] is None else str(row["gaps"])
            index = self.table.InsertItem(self.table.GetItemCount(), row["layer"])
            for col, value in enumerate((row["net"] or "No filled zone", f"{row['depth']:.3f}",
                                         coverage, gaps), 1):
                self.table.SetItem(index, col, value)
        self.details.SetLabel(
            "Coverage samples the modeled route. Gaps count runs without copper. "
            "Depth is estimated from board thickness and layer order. A same-layer zone can "
            "be modeled as a lateral return when it has a different net.")
        self.details.Wrap(max(300, self.GetClientSize().width - 25))
        self.Layout()

    def _use(self, _event):
        index = self.table.GetFirstSelected()
        if index < 0 or index >= len(self.rows):
            return
        plane = self.rows[index]["plane"]
        if plane is None:
            self.frame.set_status("This layer has no filled copper zone.")
            return
        self.frame.select_reference(plane)


class CopperCanvas(FieldCanvas):
    """Filled copper only. The field raster is deliberately never used here."""
    def set_copper(self, selection, layer):
        self.selection, self.layer = selection, layer
        if selection:
            points = selection["route_points"]
            self.bounds = (min(p[0] for p in points)-5, min(p[1] for p in points)-5,
                           max(p[0] for p in points)+5, max(p[1] for p in points)+5)
        self.fit()

    def draw(self, dc, width, height):
        dc.SetBackground(wx.Brush(wx.Colour(9, 20, 34)))
        dc.Clear()
        self.rect = None
        if not self.selection:
            return
        x0, y0, x1, y1 = self.bounds
        scale = min(max(1, width-30)/(x1-x0), max(1, height-30)/(y1-y0))*self.zoom
        left = round((width-(x1-x0)*scale)/2+self.pan[0])
        top = round((height-(y1-y0)*scale)/2+self.pan[1])
        self.rect = (left, top, (x1-x0)*scale, (y1-y0)*scale)

        def project(p):
            return round(left+(p[0]-x0)*scale), round(top+(p[1]-y0)*scale)

        def polygon(points, color):
            if len(points) < 3:
                return
            dc.SetPen(wx.Pen(wx.Colour(*color), 1, wx.PENSTYLE_TRANSPARENT))
            dc.SetBrush(wx.Brush(wx.Colour(*color)))
            dc.DrawPolygon([wx.Point(*project(p)) for p in points], 0, 0, wx.ODDEVEN_RULE)

        copper, background = (184, 117, 66), (9, 20, 34)
        for layer, polys in self.selection.get("copper_zones", []):
            if layer == self.layer:
                for poly in polys:
                    polygon(poly, copper)
        for layer, shape in self.selection.get("copper_shapes", []):
            if layer != self.layer:
                continue
            if isinstance(shape, tuple):
                points, thickness = shape
                dc.SetPen(wx.Pen(wx.Colour(*copper), max(1, round(thickness*scale))))
                for a, b in zip(points, points[1:]):
                    dc.DrawLine(*project(a), *project(b))
            else:
                polygon(shape, copper)
        for layers, hole in self.selection.get("copper_holes", []):
            if self.layer in layers:
                polygon(hole, background)

    def _motion(self, event):
        if self.drag is not None:
            return super()._motion(event)
        if self.rect:
            left, top, w, h = self.rect
            x, y = event.GetPosition()
            u, v = (x-left)/w, (y-top)/h
            if 0 <= u < 1 and 0 <= v < 1:
                x0, y0, x1, y1 = self.bounds
                self.GetParent().set_probe(f"{x0+u*(x1-x0):.2f}, {y0+v*(y1-y0):.2f} mm")


class CopperPanel(wx.Panel):
    def __init__(self, parent):
        super().__init__(parent)
        self.layer = wx.Choice(self)
        self.layer.Bind(wx.EVT_CHOICE, self._changed)
        self.canvas = CopperCanvas(self)
        self.probe = wx.StaticText(self, label="Actual filled zones, track widths, pad shapes and drill holes.")
        bar = wx.BoxSizer(wx.HORIZONTAL)
        bar.Add(wx.StaticText(self, label="Copper layer"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        bar.Add(self.layer, 0)
        fit = wx.Button(self, label="Fit")
        fit.Bind(wx.EVT_BUTTON, lambda _e: self.canvas.fit())
        bar.Add(fit, 0, wx.LEFT, 8)
        layout = wx.BoxSizer(wx.VERTICAL)
        layout.Add(bar, 0, wx.EXPAND | wx.ALL, 8)
        layout.Add(self.canvas, 1, wx.EXPAND | wx.LEFT | wx.RIGHT, 8)
        layout.Add(self.probe, 0, wx.EXPAND | wx.ALL, 8)
        self.SetSizer(layout)
        self.selection = None

    def update(self, selection):
        self.selection = selection
        self.layer.Clear()
        if selection:
            for name in selection["layers"]:
                self.layer.Append(name)
            self.layer.SetSelection(selection["layers"].index(selection["layer"]))
        self._changed(None)

    def _changed(self, _event):
        self.canvas.set_copper(self.selection, self.layer.GetStringSelection())

    def set_probe(self, text):
        self.probe.SetLabel(text)


class CouplingSketch(wx.Panel):
    def __init__(self, parent):
        super().__init__(parent, style=wx.BORDER_SIMPLE)
        self.source, self.victim = [], []
        self.caption = ""
        self.SetMinSize((-1, 140))
        self.Bind(wx.EVT_PAINT, self._paint)
        self.Bind(wx.EVT_SIZE, lambda event: (self.Refresh(), event.Skip()))

    def _paint(self, _event):
        dc = wx.AutoBufferedPaintDC(self) if self.GetBackgroundStyle() == wx.BG_STYLE_PAINT else wx.PaintDC(self)
        self.draw(dc, *self.GetClientSize())

    def draw(self, dc, w, h):
        dc.SetBackground(wx.Brush(wx.Colour(9, 20, 34)))
        dc.Clear()
        points = self.source + self.victim
        if not points:
            dc.SetTextForeground(wx.Colour(150, 172, 192))
            dc.DrawText("Select a victim to inspect its geometry.", 12, 12)
            return
        x0, x1 = min(p[0] for p in points), max(p[0] for p in points)
        y0, y1 = min(p[1] for p in points), max(p[1] for p in points)
        dc.SetTextForeground(wx.Colour(219, 231, 244))
        dc.DrawText(self.caption, 10, 5)
        scale = min(max(1, w-36)/max(0.1, x1-x0), max(1, h-60)/max(0.1, y1-y0))
        def project(p):
            return (round(w/2+(p[0]-(x0+x1)/2)*scale),
                    round(h/2+12+(p[1]-(y0+y1)/2)*scale))
        for route, color in ((self.source, (110, 235, 199)), (self.victim, (248, 113, 183))):
            dc.SetPen(wx.Pen(wx.Colour(*color), 3))
            for a, b in zip(route, route[1:]):
                dc.DrawLine(*project(a), *project(b))


class CouplingPanel(wx.Panel):
    def __init__(self, parent, frame):
        super().__init__(parent)
        self.frame, self.selection = frame, None
        self.generation, self.results = 0, []
        settings = wx.ScrolledWindow(self, style=wx.VSCROLL)
        settings.SetScrollRate(0, 12)
        self.dc = wx.CheckBox(settings, label="DC (0 Hz)")
        self.frequency = wx.TextCtrl(settings, value="100000")
        self.current = wx.TextCtrl(settings, value="1")
        self.volts = wx.TextCtrl(settings, value="1")
        self.load = wx.TextCtrl(settings, value="50")
        self.height = wx.TextCtrl(settings, value="1.6")
        self.er = wx.TextCtrl(settings, value="3")
        controls = wx.BoxSizer(wx.VERTICAL)
        controls.Add(self.dc, 0, wx.BOTTOM, 5)
        for label, control in (("Frequency (Hz)", self.frequency), ("Source current (A RMS)", self.current),
                               ("Source voltage (V RMS)", self.volts), ("Victim resistance (Ω)", self.load),
                               ("Ideal plane distance (mm)", self.height), ("Effective relative ε", self.er)):
            controls.Add(wx.StaticText(settings, label=label), 0, wx.TOP | wx.BOTTOM, 4)
            controls.Add(control, 0, wx.EXPAND | wx.BOTTOM, 3)
        calculate = wx.Button(settings, label="Estimate coupling")
        calculate.Bind(wx.EVT_BUTTON, self.calculate)
        controls.Add(calculate, 0, wx.EXPAND | wx.TOP, 10)
        settings.SetSizer(controls)
        settings.SetMinSize((225, -1))
        settings.FitInside()
        self.table = wx.ListCtrl(self, style=wx.LC_REPORT | wx.LC_SINGLE_SEL)
        for i, (label, width) in enumerate((("Victim chain", 135), ("Layer", 75), ("XY axes mm", 80),
                                          ("M nH", 70), ("C pF", 70), ("Mag µV", 85), ("Elec µV", 85))):
            self.table.InsertColumn(i, label, width=width)
        self.table.Bind(wx.EVT_LIST_ITEM_SELECTED, self._victim)
        self.sketch = CouplingSketch(self)
        self.note = wx.TextCtrl(self, value="Ideal continuous plane scenario. Select Estimate coupling.",
                                size=(-1, 65), style=wx.TE_MULTILINE | wx.TE_READONLY)
        content = wx.BoxSizer(wx.VERTICAL)
        content.Add(wx.StaticText(self, label="RMS estimates   ·   Mag = open circuit   ·   Elec = resistive load   ·   XY = centerline spacing"),
                    0, wx.ALL, 6)
        content.Add(self.table, 1, wx.EXPAND | wx.LEFT | wx.RIGHT, 6)
        content.Add(self.sketch, 0, wx.EXPAND | wx.ALL, 6)
        content.Add(self.note, 0, wx.EXPAND | wx.ALL, 6)
        layout = wx.BoxSizer(wx.HORIZONTAL)
        layout.Add(settings, 0, wx.EXPAND | wx.ALL, 10)
        layout.Add(content, 1, wx.EXPAND | wx.ALL, 4)
        self.SetSizer(layout)
        for control in (self.frequency, self.current, self.volts, self.load, self.height, self.er):
            control.Bind(wx.EVT_TEXT, self._changed)
        self.dc.Bind(wx.EVT_CHECKBOX, self._changed)

    def _clear(self):
        self.generation += 1
        self.results = []
        self.table.DeleteAllItems()
        self.sketch.source = self.sketch.victim = []
        self.sketch.Refresh()

    def select(self, selection):
        self.selection = selection
        self._clear()
        self.note.SetValue("Ideal continuous plane scenario. Select Estimate coupling.")

    def sync(self):
        if (self.dc.GetValue(), self.frequency.GetValue(), self.current.GetValue()) == (
                self.frame.dc.GetValue(), self.frame.frequency.GetValue(), self.frame.current.GetValue()):
            return
        self.dc.SetValue(self.frame.dc.GetValue())
        self.frequency.ChangeValue(self.frame.frequency.GetValue())
        self.current.ChangeValue(self.frame.current.GetValue())
        self.frequency.Enable(not self.dc.GetValue())
        self._clear()
        self.note.SetValue("Shared settings changed. Estimate coupling to update.")

    def _changed(self, _event):
        self.frequency.Enable(not self.dc.GetValue())
        if _event.GetEventObject() in (self.dc, self.frequency, self.current):
            self.frame.dc.SetValue(self.dc.GetValue())
            self.frame.frequency.ChangeValue(self.frequency.GetValue())
            self.frame.current.ChangeValue(self.current.GetValue())
            self.frame.frequency.Enable(not self.dc.GetValue())
            self.frame._settings_changed(None)
        self._clear()
        self.note.SetValue("Settings changed. Estimate coupling to update.")

    def calculate(self, _event=None):
        if not self.selection:
            self.note.SetValue("Select a track and refresh the selection first.")
            return
        try:
            f = 0 if self.dc.GetValue() else float(self.frequency.GetValue())
            amps, volts, load, h, er = (float(c.GetValue()) for c in
                                        (self.current, self.volts, self.load, self.height, self.er))
            if (not all(math.isfinite(v) for v in (f, amps, volts, load, h, er))
                    or not 0 <= f <= 1e8 or not 0 <= amps <= 1000 or not 0 <= volts <= 10000
                    or not 0.01 <= load <= 1e9 or not 0.05 <= h <= 100 or not 1 <= er <= 20):
                raise ValueError()
        except ValueError:
            self.note.SetValue("Check frequency (0–100 MHz), current, voltage, resistance, plane distance and ε.")
            return
        self._clear()
        generation, selection = self.generation, self.selection
        self.note.SetValue("Estimating local coupling…")
        def work():
            try:
                results, omitted = coupling.screen(selection, h, er, f, amps, volts, load)
                wx.CallAfter(self._done, generation, results, omitted, f)
            except Exception as error:
                wx.CallAfter(self._error, generation, str(error))
        threading.Thread(target=work, daemon=True).start()

    def _error(self, generation, message):
        if not self.frame.closed and generation == self.generation:
            self.note.SetValue("Coupling estimate failed: " + message)

    def _done(self, generation, results, omitted, frequency):
        if self.frame.closed or generation != self.generation:
            return
        self.results = results
        for row in results:
            route = row["route"]
            i = self.table.InsertItem(self.table.GetItemCount(), route["net"])
            for col, value in enumerate((route["layer"], f"{row['distance']:.3f}",
                                         f"{row['mutual_l']*1e9:.3f}", f"{row['mutual_c']*1e12:.3f}",
                                         f"{row['magnetic']*1e6:.3g}", f"{row['electric']*1e6:.3g}"), 1):
                self.table.SetItem(i, col, value)
        self.note.SetValue(f"{frequency:g} Hz · Ideal continuous plane assumed toward the board interior. "
                           f"{omitted} additional nearby chains omitted. Each row is an exact-endpoint "
                           "same-layer chain. Magnetic and electric values use different terminations "
                           "and are not added. Mint: source · Pink: victim.")
        if results:
            self.table.Select(0)

    def _victim(self, event):
        i = event.GetIndex()
        if self.selection and 0 <= i < len(self.results):
            self.sketch.source = self.selection["route_points"]
            self.sketch.victim = self.results[i]["route"]["points"]
            row = self.results[i]
            self.sketch.caption = (f"{self.selection['net']} → {row['route']['net']}   ·   "
                                   f"Mag {row['magnetic']*1e6:.3g} µV   ·   "
                                   f"Elec {row['electric']*1e6:.3g} µV RMS")
            self.sketch.Refresh()


_frame = None


class FluxScopeFrame(wx.Frame):
    def __init__(self, parent, backend=None):
        super().__init__(parent, title="FluxScope · Track analysis", size=(1030, 650),
                         style=wx.DEFAULT_FRAME_STYLE |
                         (wx.FRAME_FLOAT_ON_PARENT if parent else 0))
        self.SetMinSize((800, 520))
        self.backend = backend if backend is not None else Backend()
        self.selection = None
        self.geometry = None
        self.rows = []
        self.result = None
        self.generation = 0
        self.closed = False
        panel = wx.Panel(self)
        self.summary = wx.StaticText(panel, label="Select a straight track in the PCB editor.",
                                     style=wx.ST_ELLIPSIZE_END)
        self.summary.SetMinSize((100, -1))
        self.refresh_button = wx.Button(panel, label="Refresh selection")
        self.refresh_button.Bind(wx.EVT_BUTTON, self.refresh_selection)
        self.whole = wx.CheckBox(panel, label="Whole route")
        self.whole.SetValue(True)
        self.whole.Bind(wx.EVT_CHECKBOX, self.refresh_selection)
        header = wx.BoxSizer(wx.HORIZONTAL)
        header.Add(self.summary, 1, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        header.Add(self.whole, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        header.Add(self.refresh_button, 0)

        self.notebook = wx.Notebook(panel)
        analysis_page = wx.Panel(self.notebook)
        self.analysis = AnalysisPanel(analysis_page, self)
        settings = wx.ScrolledWindow(analysis_page, style=wx.VSCROLL)
        settings.SetScrollRate(0, 12)
        self.reference = wx.Choice(settings)
        self.reference.Bind(wx.EVT_CHOICE, self._reference_changed)
        self.dc = wx.CheckBox(settings, label="DC (0 Hz)")
        self.dc.Bind(wx.EVT_CHECKBOX, self._dc_changed)
        self.frequency = wx.TextCtrl(settings, value="100000")
        self.current = wx.TextCtrl(settings, value="1")
        self.height = wx.TextCtrl(settings, value="1")
        self.separation = wx.TextCtrl(settings, value="1.6")
        self.lateral = wx.TextCtrl(settings, value="0.5")
        self.contact = wx.TextCtrl(settings, value="2")
        self.lateral.Enable(False)
        self.copper = wx.TextCtrl(settings, value="35")
        self.calculate_button = wx.Button(settings, label="Calculate")
        self.calculate_button.Bind(wx.EVT_BUTTON, self.calculate)
        controls = wx.BoxSizer(wx.VERTICAL)
        controls.Add(wx.StaticText(settings, label="Reference copper"), 0, wx.BOTTOM, 4)
        controls.Add(self.reference, 0, wx.EXPAND | wx.BOTTOM, 10)
        controls.Add(self.dc, 0, wx.BOTTOM, 5)
        for label, control in (("Frequency (Hz)", self.frequency), ("Current (A)", self.current),
                               ("Probe above F.Cu (mm)", self.height),
                               ("Separation (mm)", self.separation),
                               ("Lateral L scale (mm)", self.lateral),
                               ("Assumed contact radius (mm)", self.contact),
                               ("Copper thickness (µm)", self.copper)):
            controls.Add(wx.StaticText(settings, label=label), 0, wx.TOP | wx.BOTTOM, 3)
            controls.Add(control, 0, wx.EXPAND | wx.BOTTOM, 4)
        controls.Add(self.calculate_button, 0, wx.EXPAND | wx.TOP, 8)
        note = wx.StaticText(settings, label="Contacts are assumed. Local inductance is heuristic.")
        note.Wrap(190)
        controls.Add(note, 0, wx.EXPAND | wx.TOP, 10)
        settings.SetSizer(controls)
        settings.SetMinSize((225, -1))
        settings.FitInside()
        body = wx.BoxSizer(wx.HORIZONTAL)
        body.Add(settings, 0, wx.EXPAND | wx.ALL, 10)
        body.Add(self.analysis, 1, wx.EXPAND)
        analysis_page.SetSizer(body)
        self.layers = LayersPanel(self.notebook, self)
        self.copper_view = CopperPanel(self.notebook)
        self.coupling = CouplingPanel(self.notebook, self)
        self.notebook.AddPage(analysis_page, "Analysis")
        self.notebook.AddPage(self.layers, "Layers")
        self.notebook.AddPage(self.copper_view, "Actual copper")
        self.notebook.AddPage(self.coupling, "Coupling")
        self.status = wx.TextCtrl(panel, value="Ready", size=(-1, 62),
                                  style=wx.TE_MULTILINE | wx.TE_READONLY)
        layout = wx.BoxSizer(wx.VERTICAL)
        layout.Add(header, 0, wx.EXPAND | wx.ALL, 10)
        layout.Add(self.notebook, 1, wx.EXPAND | wx.LEFT | wx.RIGHT, 8)
        layout.Add(self.status, 0, wx.EXPAND | wx.ALL, 10)
        panel.SetSizer(layout)
        self.Bind(wx.EVT_CLOSE, self._close)
        self.Bind(wx.EVT_WINDOW_DESTROY, self._destroyed)
        for control in (self.frequency, self.current, self.height, self.separation,
                        self.lateral, self.contact, self.copper):
            control.Bind(wx.EVT_TEXT, self._settings_changed)
        self.calculate_button.Disable()
        wx.CallAfter(self.refresh_selection)

    def set_status(self, message):
        self.status.SetValue(message)

    def refresh_selection(self, _event=None):
        if self.closed:
            return
        self.generation += 1
        generation = self.generation
        self.result = None
        self.geometry = None
        self.selection = None
        self.reference.Clear()
        self.calculate_button.Disable()
        self.analysis.update(None, None)
        self.layers.update([], None)
        self.copper_view.update(None)
        self.coupling.select(None)
        try:
            selection = snapshot(pcbnew.GetBoard(), whole=self.whole.GetValue())
        except (ValueError, RuntimeError) as error:
            self.summary.SetLabel("No track selected")
            self.set_status(str(error))
            return
        self.selection = selection
        self.copper_view.update(selection)
        self.coupling.select(selection)
        length = math.dist(selection["start"], selection["end"])
        self.summary.SetLabel(f"{selection['net']}  ·  {selection['layer']}  ·  "
                              f"Seed {length:.3f} mm  ·  {selection['route_count']} tracks")
        self.summary.SetToolTip(selection["uuid"] or "Matched by endpoints, layer and net")
        self.set_status("Inspecting filled copper…")

        def work():
            try:
                geometry = self.backend.request("/api/board", selection["data"])
                verify_selection(selection, geometry)
                rows = layer_rows(selection, geometry)
                wx.CallAfter(self._loaded, generation, geometry, rows)
            except Exception as error:
                wx.CallAfter(self._failed, generation, str(error))
        threading.Thread(target=work, daemon=True).start()

    def _loaded(self, generation, geometry, rows):
        if self.closed or generation != self.generation:
            return
        self.geometry, self.rows = geometry, rows
        self.layers.update(rows, self.selection)
        self.plane_indices = []
        for i, plane in enumerate(geometry["planes"]):
            self.plane_indices.append(i)
            self.reference.Append(f"{plane['net']} · {plane['layer']}")
        if not self.plane_indices:
            self.plane_indices = [None]
            self.reference.Append("Trace only · no filled copper zones")
            self.reference.SetSelection(0)
            self.calculate_button.Enable()
            self.calculate()
            return
        eligible = [row for row in rows if row["plane"] is not None
                    and (row["layer"] != self.selection["layer"] or
                         row["net"] != self.selection["net"])]
        if not eligible:
            self.reference.SetSelection(0)
            self._set_separation(0)
            self.calculate_button.Enable()
            self.calculate()
            return
        best = min(eligible, key=lambda row: (
            row["net"].upper().split("/")[-1] != "GND", -(row["coverage"] or 0), row["depth"]))
        self.select_reference(best["plane"], switch=False)
        self.calculate()

    def select_reference(self, plane, switch=True):
        if not self.geometry or plane not in self.plane_indices:
            return
        self.reference.SetSelection(self.plane_indices.index(plane))
        self._set_separation(plane)
        self._invalidate()
        self.calculate_button.Enable()
        if switch:
            self.notebook.SetSelection(0)
            self.set_status("Reference changed. Calculate to update the maps.")

    def _set_separation(self, plane):
        layers = self.selection["layers"]
        other = self.geometry["planes"][plane]["layer"]
        coplanar = other == self.selection["layer"]
        self.separation.Enable(not coplanar)
        self.lateral.Enable(coplanar)
        if coplanar:
            self.separation.ChangeValue("0")
            return
        distance = abs(layers.index(other) - layers.index(self.selection["layer"]))
        distance *= self.selection["thickness"] / max(1, len(layers) - 1)
        self.separation.ChangeValue(f"{distance:.4f}")

    def _invalidate(self):
        self.generation += 1
        self.result = None
        self.analysis.update(None, self.selection)

    def _settings_changed(self, _event):
        if self.closed:
            return
        self.coupling.sync()
        if not self.geometry:
            return
        self._invalidate()
        index = self.reference.GetSelection()
        self.calculate_button.Enable(index >= 0)
        self.set_status("Settings changed. Calculate to update the maps.")

    def _dc_changed(self, event):
        self.frequency.Enable(not self.dc.GetValue())
        self._settings_changed(event)

    def _reference_changed(self, _event):
        index = self.reference.GetSelection()
        if index >= 0:
            self.select_reference(self.plane_indices[index], switch=False)
            self.set_status("Reference changed. Calculate to update the maps.")

    def calculate(self, _event=None):
        if not self.selection or not self.geometry or self.reference.GetSelection() < 0:
            return
        plane = self.plane_indices[self.reference.GetSelection()]
        reference = self.geometry["planes"][plane] if plane is not None else None
        reason = None
        if reference is None:
            reason = "No filled reference copper. Refill zones in KiCad and refresh."
        elif (reference["layer"] == self.selection["layer"]
              and reference["net"] == self.selection["net"]):
            reason = "The selected track and reference have the same net."
        try:
            params = dict(path=0, plane=plane if plane is not None else 999999,
                          amps=float(self.current.GetValue()),
                          height=float(self.height.GetValue()), separation=float(self.separation.GetValue()),
                          copper=float(self.copper.GetValue()),
                          lateral=float(self.lateral.GetValue()), contact=float(self.contact.GetValue()),
                          frequency=0 if self.dc.GetValue() else float(self.frequency.GetValue()), window=12)
            if not all(math.isfinite(float(value)) for value in params.values()):
                raise ValueError
            if (abs(params["amps"]) > 1000 or not 0.05 <= params["height"] <= 100
                    or not 0 <= params["separation"] <= 100
                    or not 1 <= params["copper"] <= 500
                    or not 0.01 <= params["lateral"] <= 100
                    or not 0.05 <= params["contact"] <= 10
                    or not 0 <= params["frequency"] <= 100_000_000):
                raise ValueError
        except ValueError:
            self.set_status("Check the numeric limits: |I| ≤ 1000 A, height 0.05–100 mm, "
                            "contact 0.05–10 mm, copper 1–500 µm, frequency 0–100 MHz.")
            return
        self.generation += 1
        generation, data = self.generation, self.selection["data"]
        self.result = None
        self.analysis.update(None, self.selection)
        self.calculate_button.Disable()
        self.set_status("Solving the connected copper sheet…")

        def work():
            try:
                fallback = reason
                result = None
                if not fallback:
                    try:
                        result = self.backend.request("/api/distributed", data, **params)
                    except RuntimeError as error:
                        fallback = str(error)
                if fallback:
                    result = self.backend.request("/api/analyze", data, path=0, plane=999999,
                                                  amps=params["amps"], height=params["height"])
                    result["status"] = "trace-only"
                    result["fallbackReason"] = fallback
                wx.CallAfter(self._calculated, generation, result)
            except Exception as error:
                wx.CallAfter(self._failed, generation, str(error))
        threading.Thread(target=work, daemon=True).start()

    def _calculated(self, generation, result):
        if self.closed or generation != self.generation:
            return
        self.result = result
        self.analysis.update(result, self.selection)
        self.calculate_button.Enable()
        route_note = (" · Additional connected copper is shown as context; only the "
                      "unbranched same-layer chain is modeled."
                      if self.selection.get("route_limits") else "")
        if result.get("status") == "trace-only":
            self.set_status(
                f"Trace only · {result['forwardPeak']:.2f} µT · {result['fallbackReason']} "
                f"No return field or sheet current was calculated.{route_note}")
            return
        warning = " · Zones may need refilling in KiCad." if self.selection["stale"] else ""
        lateral = " · Hypothetical lateral return; links may cross other copper." if result["coplanar"] else ""
        self.set_status(
            f"Trace {result['forwardPeak']:.2f} µT  ·  With return {result['combinedPeak']:.2f} µT  ·  "
            f"Pitch {result['pitch']:.3f} mm  ·  KCL {result['residual']:.1e}  ·  "
            f"Hypothetical links {result['links'][0]:.2f}/{result['links'][1]:.2f} mm{lateral}{warning}{route_note}")

    def _failed(self, generation, message):
        if self.closed or generation != self.generation:
            return
        self.result = None
        self.analysis.update(None, self.selection)
        self.calculate_button.Enable(bool(self.geometry and self.reference.GetSelection() >= 0))
        self.set_status(message)

    def _cleanup(self):
        global _frame
        if self.closed:
            return
        self.closed = True
        self.generation += 1
        self.backend.close()
        if _frame is self:
            _frame = None

    def _close(self, event):
        self._cleanup()
        event.Skip()

    def _destroyed(self, event):
        if event.GetEventObject() is self:
            self._cleanup()
        event.Skip()

    def Destroy(self):
        if hasattr(self, "closed"):
            self._cleanup()
        return super().Destroy()


class FluxScopeAction(pcbnew.ActionPlugin):
    def defaults(self):
        self.name = "FluxScope"
        self.category = "PCB analysis"
        self.description = "Analyze the selected track and reference copper layers"
        self.show_toolbar_button = True
        self.icon_file_name = str(Path(__file__).with_name("icon.png"))

    def Run(self):
        global _frame
        if _frame and not _frame.closed:
            _frame.Show()
            _frame.Raise()
            _frame.refresh_selection()
            return
        try:
            parent = wx.GetActiveWindow()
            if parent:
                parent = wx.GetTopLevelParent(parent)
            _frame = FluxScopeFrame(parent)
            _frame.Show()
        except (OSError, RuntimeError) as error:
            wx.MessageBox(str(error), "FluxScope", wx.OK | wx.ICON_ERROR)
