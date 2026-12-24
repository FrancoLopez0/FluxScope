"""Run with KiCad's bundled Python and the path to the built fluxscope.exe."""
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import time
import urllib.error
import urllib.request

import pcbnew
import wx

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location(
    "fluxscope_test_module", Path(sys.argv[2]).resolve() if len(sys.argv) > 2
    else ROOT / "kicad-plugin/fluxscope/plugin.py")
plugin = importlib.util.module_from_spec(spec)
spec.loader.exec_module(plugin)


def pump(app, predicate, timeout=20):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.Yield()
        if predicate():
            return
        time.sleep(0.02)
    raise AssertionError("Timed out waiting for the UI")


def main():
    app = wx.App(False)
    app.SetAssertMode(wx.APP_ASSERT_EXCEPTION)
    wx.Log.SetActiveTarget(wx.LogStderr())
    wx.Log.SetLogLevel(wx.LOG_Error)
    executable = Path(sys.argv[1]).resolve()
    fixture = tempfile.TemporaryDirectory(prefix="plugin-test-", dir=ROOT / "target")
    demo = Path(fixture.name) / "demo.kicad_pcb"
    original = (ROOT / "src/demo-slotted.kicad_pcb").read_bytes()
    demo.write_bytes(original)
    board = pcbnew.LoadBoard(str(demo))
    track = list(board.GetTracks())[0]
    try:
        plugin.snapshot(board)
        raise AssertionError("An unselected track was accepted")
    except ValueError:
        pass
    track.SetSelected()
    before = (board.GetFileName(), track.m_Uuid.AsString(), track.GetWidth(),
              track.GetStart().x, track.GetEnd().x)
    selected = plugin.snapshot(board)
    assert selected["uuid"] == track.m_Uuid.AsString()
    backend = plugin.Backend(executable)
    print("Backend started", flush=True)
    frame = None
    old_get_board = pcbnew.GetBoard
    try:
        geometry = backend.request("/api/board", selected["data"])
        plugin.verify_selection(selected, geometry)
        rows = plugin.layer_rows(selected, geometry)
        assert any(row["layer"] == "B.Cu" and row["plane"] is not None for row in rows)
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        request = urllib.request.Request(
            f"http://127.0.0.1:{backend.port}/api/board", data=selected["data"], method="POST")
        try:
            opener.open(request, timeout=5)
            raise AssertionError("Unauthenticated request was accepted")
        except urllib.error.HTTPError as error:
            assert error.code == 403
        plane = next(row["plane"] for row in rows if row["layer"] == "B.Cu")
        for frequency in (0, 1_000_000):
            result = backend.request("/api/distributed", selected["data"], path=0, plane=plane,
                                     amps=1, height=1, separation=1.6, copper=35,
                                     frequency=frequency, window=16)
            assert result["status"] == "distributed" and result["residual"] < 1e-5
            assert result["densityPeak"] > 0 and result["combinedPeak"] > 0
        assert before == (board.GetFileName(), track.m_Uuid.AsString(), track.GetWidth(),
                          track.GetStart().x, track.GetEnd().x)
        assert demo.read_bytes() == original

        print("HTTP checks passed", flush=True)
        pcbnew.GetBoard = lambda: board
        frame = plugin.FluxScopeFrame(None, backend=backend)
        print("Frame created", flush=True)
        # Keep the frame hidden during the automated test.
        frame.separation.ChangeValue("1.6")
        pump(app, lambda: frame.result is not None)
        print("Initial solve displayed", flush=True)
        for mode in range(4):
            frame.analysis.mode.SetSelection(mode)
            frame.analysis._mode(None)
            assert frame.analysis.canvas.bitmap is not None
        frame.dc.SetValue(True)
        frame._dc_changed(None)
        assert not frame.frequency.IsEnabled() and frame.result is None
        frame.calculate()
        pump(app, lambda: frame.result is not None)
        assert frame.result["frequency"] == 0
        frame.notebook.SetSelection(1)
        assert frame.layers.table.GetItemCount() >= 2
        frame.select_reference(plane)
        assert frame.result is None and frame.notebook.GetSelection() == 0
        # Same-layer, different-net copper uses zero Z separation. The
        # default radius fails safely, while an explicit larger radius works.
        coplanar = b"""(kicad_pcb (general (thickness 1.6))
          (layers (0 "F.Cu" signal) (31 "B.Cu" signal))
          (segment (start -6.38 2) (end -2.89 8) (layer "B.Cu") (net "SIGNAL"))
          (zone (net "GND") (layer "B.Cu")
            (filled_polygon (layer "B.Cu") (pts (xy 0 0)(xy 10 0)(xy 10 10)(xy 0 10)))))"""
        geometry = backend.request("/api/board", coplanar)
        frame.selection = dict(selected, data=coplanar, net="SIGNAL", layer="B.Cu",
                               start=(-6.38, 2), end=(-2.89, 8))
        frame.reference.Clear()
        frame.contact.ChangeValue("2")
        frame._loaded(frame.generation, geometry, plugin.layer_rows(frame.selection, geometry))
        pump(app, lambda: frame.result is not None)
        assert frame.result["status"] == "trace-only"
        assert not frame.separation.IsEnabled() and frame.lateral.IsEnabled()
        frame.contact.ChangeValue("8")
        frame._settings_changed(None)
        frame.calculate()
        pump(app, lambda: frame.result is not None)
        assert frame.result["status"] == "distributed"
        assert frame.result["coplanar"] and frame.result["traceZ"] == frame.result["planeZ"]
        assert frame.analysis.mode.GetSelection() == 0
        # No reference must still produce an actionable trace-only map.
        frame.geometry["planes"] = []
        frame.plane_indices = [None]
        frame.reference.Clear()
        frame.reference.Append("Trace only")
        frame.reference.SetSelection(0)
        frame.calculate()
        pump(app, lambda: frame.result is not None)
        assert frame.result["status"] == "trace-only"
        assert frame.result["combinedPeak"] is None
        assert frame.analysis.mode.GetSelection() == 2
        assert not frame.analysis.mode.IsEnabled()
        frame.Destroy()
        pump(app, lambda: frame.closed)
        assert backend.process is None
        print("KiCad selection, immutable snapshot, authenticated HTTP, DC/AC, "
              "wx modes, layer switching and destruction: PASS")
    finally:
        pcbnew.GetBoard = old_get_board
        if frame is not None and not frame.closed:
            frame.Destroy()
            if app:
                app.Yield()
        backend.close()


if __name__ == "__main__":
    main()
