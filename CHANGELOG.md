# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.1.1] - 2026-12-18

### Fixed

- Angled retracts were treated as model collisions when the retract segment started on the model floor (for example a Trace with 0 mm bottom stock to leave), so the angled move did not run. Start contact alone is no longer a collision (`plunge_path.py`).

### Docs

- Documented feedrates and how to change them in `README.md` and `README_ja.md`.

## [0.1.0] - 2026-12-18

### Added

- Plunge conversion from ten Fusion strategies: 2D Pocket, 2D Contour, 2D Adaptive, Slot, 3D Adaptive, Parallel, Spiral, Morphed Spiral, Radial, and Trace (source traces have no MFPlunge attribute; Z follows the curve)
- Eight UI languages: English, Japanese, German, Italian, Simplified Chinese, Traditional Chinese, Russian, and Korean
- Predrill operation selection for engagement subtraction
- Optional start extension outside the stock
- Retract clearance checks and engagement (bite) checks
- Performance improvements for dense toolpaths (sketch display deferral, trace binding order, model-distance early outs, Python hot-path cleanup)
- Add-in version shown in the Text Command log, dialog info, and completion notice
