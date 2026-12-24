"""Exercise the actual canvas drawing path with KiCad's bundled Python."""
import argparse
import importlib.util
import math
from pathlib import Path

import wx

ROOT = Path(__file__).resolve().parents[2]


def load_plugin(path):
    spec = importlib.util.spec_from_file_location("fluxscope_render_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def render(canvas, width=640, height=420):
    bitmap = wx.Bitmap(width, height, 24)
    dc = wx.MemoryDC(bitmap)
    try:
        canvas.draw(dc, width, height)
    finally:
        dc.SelectObject(wx.NullBitmap)
    return bitmap.ConvertToImage()


def pixel(image, x, y):
    return image.GetRed(x, y), image.GetGreen(x, y), image.GetBlue(x, y)


def check_modes(canvas):
    width, height = 8, 4
    ramp = [100 * x / (width - 1) for _ in range(height) for x in range(width)]
    density = [None if i % width == 0 else v for i, v in enumerate(ramp)]
    result = {"width": width, "height": height, "bounds": [0, 0, 8, 4],
              "forwardPeak": 100, "combinedPeak": 80, "densityPeak": 100,
              "forward": ramp, "combined": [v * 0.8 for v in ramp],
              "difference": [2 * v - 100 for v in ramp],
              "density": {"width": width, "height": height, "bounds": [0, 0, 8, 4],
                          "values": density}}
    selection = {"start": (0, 2), "end": (8, 2)}
    for mode in ("density", "combined", "forward", "difference", "trace-only"):
        current = (dict(result, status="trace-only", combinedPeak=None)
                   if mode == "trace-only" else result)
        canvas.mode = "forward" if mode == "trace-only" else mode
        canvas.set_result(current, selection)
        image = render(canvas)
        left, top, w, h = canvas.rect
        samples = [pixel(image, left + int(w * (x + 0.5) / width),
                         top + int(h * 0.25)) for x in range(width)]
        assert len(set(samples)) >= 4, (mode, samples)
        assert not any(min(rgb) > 245 for rgb in samples), (mode, samples)
        if mode == "density":
            assert max(abs(a - b) for a, b in zip(samples[0], (9, 20, 34))) < 8, samples
        # The middle row contains the selected track overlay.
        track_pixel = pixel(image, left + w // 2, top + h // 2)
        assert track_pixel[0] > 180 and track_pixel[2] > 120, (mode, track_pixel)
    print("Opaque canvas pixels: density, combined, forward, difference, trace-only PASS")


def check_copper(plugin, frame):
    canvas = plugin.CopperCanvas(frame)
    square = [(0, 0), (8, 0), (8, 8), (0, 8)]
    selection = dict(route_points=[(0, 0), (8, 8)],
                     copper_zones=[("B.Cu", [square])],
                     copper_holes=[(["B.Cu"], plugin._slot((4, 4), (2, 2), 0))])
    for layer in ("B.Cu", "F.Cu"):
        canvas.set_copper(selection, layer)
        image = render(canvas, 390, 390)
        assert pixel(image, 195, 195) == (9, 20, 34)
        assert pixel(image, 235, 195) == ((184, 117, 66) if layer == "B.Cu" else (9, 20, 34))
    print("Layer isolation and drill cutouts PASS")


def board_preview(plugin, canvas, args):
    import pcbnew
    board = pcbnew.LoadBoard(str(args.board))
    matches = []
    for track in board.GetTracks():
        if (track.GetClass() == "PCB_TRACK" and track.GetNetname() == args.net
                and track.GetLayer() == pcbnew.B_Cu
                and abs(track.GetLength() / 1_000_000 - args.length) < 0.0006):
            matches.append(track)
    if not matches:
        raise ValueError("No matching bottom-copper track")
    matches[0].SetSelected()
    selection = plugin.snapshot(board)
    backend = plugin.Backend(args.solver)
    try:
        geometry = backend.request("/api/board", selection["data"])
        plugin.verify_selection(selection, geometry)
        assert selection["route_count"] >= 1 and selection["context"]
        result = backend.request("/api/analyze", selection["data"], path=0, plane=999999,
                                 amps=1, height=1)
    finally:
        backend.close()
    canvas.mode = "forward"
    canvas.set_result(result, selection)
    image = render(canvas, 900, 560)
    if not image.SaveFile(str(args.output), wx.BITMAP_TYPE_PNG):
        raise RuntimeError("Could not save preview")
    print(f"Local preview written; {selection['route_count']} tracks, "
          f"sampled peak {result['forwardPeak']:.2f} µT")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--plugin", type=Path, default=ROOT / "kicad-plugin/fluxscope/plugin.py")
    parser.add_argument("--board", type=Path)
    parser.add_argument("--net")
    parser.add_argument("--length", type=float)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--solver", type=Path)
    args = parser.parse_args()
    app = wx.App(False)
    app.SetAssertMode(wx.APP_ASSERT_EXCEPTION)
    wx.Log.SetActiveTarget(wx.LogStderr())
    wx.Log.SetLogLevel(wx.LOG_Error)
    plugin = load_plugin(args.plugin)
    frame = wx.Frame(None)
    canvas = plugin.FieldCanvas(frame)
    try:
        check_modes(canvas)
        check_copper(plugin, frame)
        if args.board:
            if not all((args.net, args.length, args.output, args.solver)):
                parser.error("Preview requires --net, --length, --output and --solver")
            board_preview(plugin, canvas, args)
    finally:
        frame.Destroy()
        app.Yield()


if __name__ == "__main__":
    main()
