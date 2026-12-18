# Plunge Roughing for Autodesk Fusion

[日本語版 README](README_ja.md)

Fusion add-in that converts an existing 2D/3D toolpath into a plunge-roughing **Trace** operation.

- Repository: https://github.com/ManufacturingFoundations/fusion-plunge-roughing
- License: [MIT](LICENSE)
- Author: Yutaka Higuchi / [Manufacturing Foundations](https://manufacturingfoundations.com)

## Overview

Select a supported CAM operation, set the forward step and retract, then create a Trace made of short plunge-and-retract segments. The source operation keeps the machining boundary; the add-in samples its posted path and rebuilds plunges.

## Supported strategies (10)

| Strategy | Notes |
| --- | --- |
| 2D Pocket | Rough (and optional finish retracts) |
| 2D Contour | Final-depth cutting |
| 2D Adaptive | Horizontal cutting; dense points possible |
| Slot | Final-depth horizontal cutting |
| 3D Adaptive | Horizontal levels; Z stacking |
| Parallel | Surface path with Z |
| Spiral | Surface path with Z |
| Morphed Spiral | Surface path with Z |
| Radial | Surface path with Z |
| Trace | Each point keeps its own Z along the curve. Add-in output (with MFPlunge) is edited, not used as a source |

## Languages (8)

English, Japanese, German, Italian, Simplified Chinese, Traditional Chinese, Russian, Korean.

The UI follows the Fusion display language when possible. Translation improvements are welcome via pull requests or issues.

## Install

Verified on **Windows**. **macOS is not verified** yet.

1. Download the latest `PlungeRoughing-v*.zip` from [GitHub Releases](https://github.com/ManufacturingFoundations/fusion-plunge-roughing/releases).
2. Unzip to a folder you keep (for example under your Fusion AddIns directory).
3. In Fusion: **Utilities → Scripts and Add-Ins → Add-Ins → green +** and select the folder that contains `PlungeRoughing.manifest`.
4. Run **Plunge Roughing**. On the **Manufacture** workspace, **Milling → Modify**, use **Plunge conversion**.

## Basic usage

1. Open a Manufacture setup that already has a supported toolpath.
2. Start **Plunge conversion**.
3. Choose the **source operation**.
4. Set **Forward step** (default suggestion is about 15% of the tool diameter).
5. Set **Retract distance** and **Retract angle** (10–90°).
6. Optionally choose a **Predrill operation** (engagement subtraction) and **Extend the start outside the stock**.
7. Confirm. The add-in creates a Trace, stores settings in `MFPlunge` attributes, and suppresses the source operation.

To edit later: select the plunge Trace and use **Edit plunge** (or the marking menu).

## Notes

- To change the forward step, retract, predrill, or any other saved setting after conversion, use **Edit plunge**. Do not delete the plunge operation and build a replacement by hand.
- If you do delete a plunge operation manually, also delete the `Plunge_...` sketches left in the **Design** workspace. Sketches left behind make the document slow to open.

## Feedrates

- **Plunge feedrate** is taken from the source operation's Plunge feedrate (`tool_feedPlunge`).
- **Angled retract feedrate** starts at `1000 mm/min`. It is stored as the new operation's Cutting feedrate.
- **Retract / lift feedrate** starts at `10000 mm/min`. A Trace cannot raise Z with G0, so this value is stored as the Lead-out feedrate.
- To change them, right-click the plunge operation and open Fusion's **Edit**. Set each feedrate on the **Tool** tab. Running the add-in's **Edit plunge** again restores the angled retract to `1000 mm/min` and the lift to `10000 mm/min`.
- After conversion the source operation is suppressed, so a feedrate change in the tool library does not update it. To change the source feedrate, edit that operation directly, or unsuppress it and update it.

## Video tutorial

*(YouTube URL will be added here.)*

Placeholder: `https://www.youtube.com/watch?v=VIDEO_ID`

## Sample files

See [`samples/README.md`](samples/README.md). Sample `.f3d` files will be placed in `samples/` for download and practice.

## Safety

Always verify the result with Fusion simulation, then a dry run / low-feed trial cut on the machine before production.

This software is provided under the MIT License **without warranty**. You are responsible for safe machining.

## Bug reports

Please open a [GitHub Issue](https://github.com/ManufacturingFoundations/fusion-plunge-roughing/issues) and include:

- OS and Fusion version
- Source strategy and key settings (forward step, retract, predrill, extend start)
- What went wrong
- A `.f3d` if possible, plus Text Command / add-in log text

A bug report template is available under `.github/ISSUE_TEMPLATE/`.

## Contact

- Web: https://manufacturingfoundations.com
- GitHub: https://github.com/ManufacturingFoundations/fusion-plunge-roughing
