# FluxScope

FluxScope is a local KiCad copper and magnetic-field workstation. It runs a
Rust HTTP server and renders interactive 2D and orthographic 3D views in the
browser. No external services or dependencies are required.

## Download for Windows

**[Download FluxScope v0.1.0 for Windows x64](https://github.com/FrancoLopez0/FluxScope/releases/download/v0.1.0/FluxScope-v0.1.0-windows-x64.zip)**

1. Extract the ZIP to a folder.
2. Double-click `fluxscope.exe`.
3. Open http://127.0.0.1:8787 in your browser.

Keep the console window open while using FluxScope. Press **Ctrl+C** in that
window or close it to stop the server. The executable is portable and does
not require Rust or KiCad to be installed.

If the port is already in use, close the other FluxScope window or launch
from PowerShell with a different port.

```powershell
$env:FLUXSCOPE_PORT = "8788"
.\fluxscope.exe
```

Then open http://127.0.0.1:8788. If the page does not load, check the console
for the listening address or an error. The release checksum is published
alongside the ZIP in `SHA256SUMS.txt`.

## Quick start

The slotted-ground demo opens automatically. Compare it with **Demo · solid
GND**, change the frequency from DC to an AC value, and select **Calculate
fields**. Switch between **Current density**, **With return**, **Trace only**
and **Difference**. Use **3D view** to orbit the layers.

Use **Open PCB** to load a KiCad board with filled copper zones. Choose a
forward path and its return zone, then calculate. Search by net or path ID.
Check the contact assumptions and mesh pitch before interpreting the result.

## Build from source

Install stable Rust and run `cargo run --release`. Open
http://127.0.0.1:8787. Set `FLUXSCOPE_PORT` to use another loopback port.
Board contents are processed locally.

Open a KiCad PCB with filled zones, choose a forward path and a return zone,
then calculate. Search paths by net or stable board-local ID. On larger boards
the app suggests a path with a connected mesh when one can be found. Use
**Focus analysis** for the local mesh and **Full board** for the overview.
Drag to pan or orbit and use the wheel to zoom. Toggle layers and switch between
sheet current, trace-only field, field with return and the difference.

## Distributed sheet model

The solver discretizes filled copper into a four-neighbor resistor network in
a local window around the forward path. The adjustable mesh margin sets its
extent. The window boundary is insulated, so enlarge it to check sensitivity.
The reported pitch changes with the window and board geometry. Narrow necks,
clearances and endpoint contacts can be sensitive to resolution. Filled polygon
holes and zero-width KiCad contour seams are handled during mesh construction.

At DC each square has resistance ρ/t with copper resistivity
1.72 × 10⁻⁸ Ω·m and editable thickness. At nonzero frequency each edge uses
complex impedance R + jωL. The local heuristic is
L = μ₀h(1 + (d/h)²), where h is the assumed layer separation and d is distance
to the forward path. It favors nearby return current as frequency increases.
This is a qualitative local model. It omits mutual inductance, skin and
proximity effects, dielectric coupling, displacement current and radiation.
It does not establish EMC compliance.

The grounded complex symmetric system is solved iteratively and rejected if
the current-conservation residual exceeds tolerance. Contacts to the sheet are
assumed. An endpoint can have an explicitly reported initial gap of at most
2 mm before reaching copper. Actual vias, pads and source/load connections
must be verified in the design. Disconnected islands are excluded. A failed
mesh is reported rather than routed through a gap.

The density view shows the magnitude of the complex sheet-current vector in
A/m, estimated from adjacent edge currents divided by cell width. The magnetic
field sums finite-filament Biot–Savart contributions from the forward trace,
sheet edges and assumed contacts. Field values in µT are the norm of the
complex vector phasor for the input current amplitude. The two field views
share a scale. Peaks are sampled within a fixed local observation window around
the forward path. The sheet outside the mesh is omitted.

The alternate filament model estimates a single proximity-weighted return
route. It is frequency independent. Both models use straight tracks and
filled copper zones. Curved tracks, finite trace width, component bodies,
actual contact topology and most drawing primitives are excluded. Copper layer
centers are read from the KiCad stackup when present and otherwise estimated
from board thickness.

## Verification

Run `cargo test` for parser, field, continuity, disconnected-island, slot,
stitched-hole and frequency-distribution tests. Run `cargo build --release`
for the optimized executable.
