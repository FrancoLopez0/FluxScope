# FluxScope

Inspect return paths, sheet current and magnetic fields on a KiCad PCB.
Run FluxScope inside the PCB Editor or explore a board in a local browser.
Both editions include the Rust solver and process board data locally.

## Install in KiCad 9 or 10 on Windows x64

**[Download the FluxScope v0.2.0 installer](https://github.com/FrancoLopez0/FluxScope/releases/download/v0.2.0/FluxScope-v0.2.0-KiCad-Setup-x64.exe)**
· [Manual plugin ZIP](https://github.com/FrancoLopez0/FluxScope/releases/download/v0.2.0/FluxScope-v0.2.0-KiCad-x64.zip)
· [Release and SHA-256 checksums](https://github.com/FrancoLopez0/FluxScope/releases/tag/v0.2.0)

1. Close KiCad. The installer is unsigned. Verify your download against
   `SHA256SUMS.txt` with `Get-FileHash .\FluxScope-v0.2.0-KiCad-Setup-x64.exe`.
2. Run the installer, choose the KiCad version and check the displayed folder.
   Click **Install** or **Update**. Repeat for a second version if needed.
   Installation is per user and requires no administrator rights.
3. Open a board in PCB Editor. Refill zones, select one straight track segment
   and choose **Tools → External Plugins → FluxScope**.
4. In **Analysis**, choose a reference zone, current and frequency, then click
   **Calculate**. Compare the field with and without the return path.
   Use **Layers** to check coverage, **Actual copper** to inspect a layer
   and **Coupling** to screen nearby traces for induced voltage.

If the menu entry is missing, check that `fluxscope\__init__.py` is directly
under the selected version's `scripting\plugins` directory and restart KiCad.
For custom KiCad data directories, use the manual ZIP. To uninstall, close
KiCad and remove only the `fluxscope` folder from that plugins directory.
See the [plugin guide](kicad-plugin/README.md) for backup recovery,
troubleshooting, model assumptions and controls.

## Standalone browser edition

**[Download the portable Windows x64 ZIP](https://github.com/FrancoLopez0/FluxScope/releases/download/v0.2.0/FluxScope-v0.2.0-windows-x64.zip)**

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

### Browser quick start

The slotted-ground demo opens automatically. Compare it with **Demo · solid
GND**, change the frequency from DC to an AC value, and select **Calculate
fields**. Switch between **Current density**, **With return**, **Trace only**
and **Difference**. Use **3D view** to orbit the layers.

Use **Open PCB** to load a KiCad board with filled copper zones. Choose a
forward path and its return zone, then calculate. Search by net or path ID.
Check the contact assumptions and mesh pitch before interpreting the result.

On larger boards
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

## Build and verify

With stable Rust, use `cargo run --release` for the browser edition.
To package on Windows x64, install the Rust MSVC toolchain, Visual Studio
C++ Build Tools with a Windows SDK and the .NET Framework 4.x C# compiler.
From the repository root in PowerShell, run

```powershell
cargo test --locked --target x86_64-pc-windows-msvc
.\packaging\windows\build.ps1
```

The script builds the solver and installer, checks fresh install, update
and rollback under `target`, and writes the installer, two ZIPs and
`SHA256SUMS.txt` to `target/release-assets`. See the
[plugin tests](kicad-plugin/README.md#source-verification) for KiCad integration.
