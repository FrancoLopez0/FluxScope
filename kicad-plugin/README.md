# FluxScope for KiCad

Native Windows x64 KiCad action plugin for inspecting a selected straight
track, reference copper, sheet-current density and magnetic-field estimates.
The portable solver is bundled. Rust and a separate browser are not required.

## Install

Close KiCad and run the [Windows x64 installer](https://github.com/FrancoLopez0/FluxScope/releases/download/v0.2.0/FluxScope-v0.2.0-KiCad-Setup-x64.exe).
Choose KiCad 9.0 or 10.0, confirm the path and click **Install** or **Update**.
The installer checks standard Program Files locations for KiCad and uses the
current Windows Documents folder, including redirected Documents folders.
Both versions can be selected even if detection misses a custom installation.
Run it once for each version. Restart PCB Editor after installation.

### Manual installation

1. Close KiCad and download the [plugin ZIP](https://github.com/FrancoLopez0/FluxScope/releases/download/v0.2.0/FluxScope-v0.2.0-KiCad-x64.zip).
2. Extract the ZIP.
3. Copy the extracted `fluxscope` folder into KiCad's user scripting plugins
   directory. For a standard Windows installation this is
   `Documents\KiCad\10.0\scripting\plugins`. For KiCad 9 use the
   corresponding `9.0` directory. If your KiCad user data directory is
   redirected, use its `scripting\plugins` subdirectory.
4. Reopen the PCB Editor. FluxScope appears under **Tools → External Plugins**
   and on the plugin toolbar. Keep the entire folder together.

The installed folder contains `__init__.py`, `plugin.py`, `coupling.py`, `icon.png` and
`fluxscope.exe`. No separate solver installation is necessary.
This plugin uses the KiCad Python action-plugin interface. It has been tested
with KiCad 10 and KiCad 9 on Windows x64.

### Update, restore or uninstall

Close KiCad before changing files. An installer update moves the previous
`fluxscope` directory to `scripting\FluxScope-backup-<timestamp>` before
activating the new version. For a manual update, first move the old folder
outside `plugins`. To uninstall, remove only `scripting\plugins\fluxscope`.
To restore a backup, move it back to `scripting\plugins` after uninstalling
and rename it to `fluxscope`. Remove unwanted backups separately.

## Use

1. Refill copper zones in KiCad if needed.
2. Select exactly one straight track segment in the PCB Editor.
3. Open **FluxScope**. The modeless window stays open while you edit the PCB.
4. Choose a reference copper zone in **Analysis**, or select a row in **Layers**
   and choose **Use selected reference**. A different-net zone on the same
   copper layer can be modeled as a lateral return. The layer table reports sampled
   coverage and gaps along the modeled route.
5. Choose **DC (0 Hz)** or enter an AC frequency in Hz. Adjust current,
   probe height, estimated separation and copper thickness as needed. For a
   coplanar reference, separation is fixed at zero and the separate **Lateral
   L scale** controls the heuristic inductance. Select
   **Calculate** to update.
6. Switch the map between sheet current (A/m), field with return, trace-only
   field and their difference (µT). Hover over the map to inspect values.
   Select another track in KiCad and use **Refresh selection**.
7. **Whole route** is enabled by default. The map follows the selected
   unbranched, same-layer chain. Mint marks the modeled route, pink marks the
   seed segment, and amber marks connected copper outside that chain. Nearby
   tracks, pads and vias are shown as passive context. Turn off **Context** to
   hide them, drag to pan, use the mouse wheel to zoom, and select **Fit** to
   reset the view. Turn off **Whole route** to analyze only the seed segment.

The plugin snapshots the modeled route and filled copper in memory.
It does not save or modify the board. The bundled solver listens on an
ephemeral loopback port, requires a per-window token and stops when the window
closes. No external service receives board data.

## Interpretation and limits

The analysis follows straight segments through shared pads and vias when
the same-layer chain is unambiguous. It stops at branches, curved tracks and
layer changes. Short straight chords inside shared pads or vias approximate
the connection between track endpoints. Additional connected copper is shown
as context and carries no modeled current. Connections at mid-segment
intersections may not be followed. Context shapes are simplified for display.
The model assumes contacts at the chain endpoints and a connected return on
the chosen reference zone.
**Assumed contact radius** defaults to 2 mm and can be explicitly increased
up to 10 mm for a hypothetical connection. The status reports the actual
modeled gaps. Lateral links may cross other copper and do not prove physical
connectivity. Inspect the real layout before interpreting them.

If the reference is missing, shares the selected track's net on the same
layer, or cannot connect within the chosen radius, the window displays the
trace-only field and the reason. It provides no sheet-current or combined-field
estimate for that case. Select another reference or change the assumed radius
only when a hypothetical connection is useful.

Coverage uses samples along the modeled route. Layer distances are estimated from the board
thickness and copper-layer order; check the editable separation against the
actual stackup. The solver uses a local insulated mesh window, with a
frequency-dependent complex impedance and heuristic local inductance.
For interlayer returns the inductance scale uses layer separation. For
coplanar returns it uses the separately editable lateral scale, with no
invented vertical separation.
It omits mutual inductance, skin effect, dielectric coupling, radiation and
actual source/load topology. Results are qualitative estimates and do not
establish EMC compliance. Narrow copper features can depend on mesh pitch.

## Troubleshooting

If FluxScope is missing from the menu, confirm the folder is directly inside
the versioned `scripting\plugins` directory and restart KiCad. If the window
reports no filled zone, refill zones and refresh the selection.
If the solver does not start, check that all five files are present together,
verify the original download against the [release checksums](https://github.com/FrancoLopez0/FluxScope/releases/tag/v0.2.0)
and check whether local security software blocked the executable.

## Actual copper and coupling

**Actual copper** shows a single layer using KiCad's filled zone polygons,
tracks, approximated arcs, via and pad shapes and drill cutouts. Refill zones
and refresh after edits. This view omits copper text and graphic primitives.
In **Analysis**, magnetic field colors also extend into air and board cutouts.

In **Coupling**, set frequency or DC and RMS source current (shared with
Analysis). Enter RMS source voltage, equivalent victim resistance to reference,
ideal plane distance and effective relative permittivity. Click **Estimate
coupling** and select a row to compare the source (mint) with a neighbor (pink).
This works even when Analysis has no connected return. The largest individual
estimate ranks first. XY distances are between projected track centerlines.

- **Mag** is open-circuit RMS EMF, 2πf |M| I. The calculation integrates
  oriented line segments with an opposing image in an ideal continuous plane.
- **Elec** is RMS voltage into R, 2πf Cm R V / √(1 + (2πf Cv R)²).
  Near-parallel overlaps use round-wire potential coefficients with effective
  radius about one quarter of track width. Cv includes the victim's own
  capacitance. Perpendicular crossings and fringe capacitance are omitted.

These estimates have different terminations. Do not add them. Steady DC gives
zero for both. The assumed plane extends toward the board interior, independently
of the actual fills and gaps. Layers are evenly spaced and conductors at or
beyond that plane are excluded. Results screen electrically short sinusoidal
routes. Return discontinuities, transmission-line effects, common impedance,
edge spectra and actual receiver circuits can change measured noise.

Each victim is a same-layer chain of straight tracks sharing exact endpoints.
Branches, pads with offset endpoints and vias can split a net into several rows.
The source net and common supply and ground names are excluded. The search
keeps up to 100 closest chains within the larger of 5 mm and ten plane distances.

## Source verification

From the repository root, run `cargo test`. Build the Windows solver with
`cargo build --release --target x86_64-pc-windows-msvc`, then place the
resulting executable beside `plugin.py` for local development.
The integration test can be run with KiCad's bundled Python:

```powershell
$python = "C:\Program Files\KiCad\10.0\bin\python.exe"
& $python kicad-plugin/tests/integration.py target/x86_64-pc-windows-msvc/release/fluxscope.exe
& $python kicad-plugin/tests/rendering.py
& $python kicad-plugin/tests/test_coupling.py
```

Use `9.0` in the path to test KiCad 9. The integration test uses an isolated
copy of the included demo.
