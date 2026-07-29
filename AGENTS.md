# Repository Guidelines

## Project Structure & Module Organization
This repository implements LEO GNSS PPP and orbit evaluation in Python. Entry points are `MainLEOCycle.py` for real-time slip detection plus PPP, `_mainLEO.py` for PPP with external slip files, and `PlotDiff.py` for orbit comparison. Core code lives in `gposPy/`: `prep/` handles observation preparation and cycle slips, `pos/` contains SPP, PPP, Kalman filtering, and ambiguity resolution, `ioGnss/` handles product I/O, and `com/` provides coordinate and epoch utilities. Put post-processing scripts in `PlotPost/`; keep inputs under `data/` and generated results under `out/`, `out_float/`, or `PlotPost/PlotData/`.

## Build, Test, and Development Commands
Use Python 3 with NumPy, SciPy, and Matplotlib installed. Run the main workflows directly:

```bash
python3 MainLEOCycle.py       # real-time slip detection and PPP
python3 _mainLEO.py           # PPP using an external slip CSV
python3 PlotDiff.py           # compare PPP and reference SP3 files
python3 PlotPost/ReadPlotRes.py  # example post-processing plot
```

There is no repository-wide automated test runner or formatter. Before changing algorithms, run the affected entry point with a small, available data set and inspect generated text, SP3, CSV, and plot outputs. Keep exploratory scripts separate from reusable `gposPy` modules.

## Coding Style & Naming Conventions
Follow existing Python style: four-space indentation, `snake_case` for functions and variables, `PascalCase` for classes, and descriptive module names such as `slip_realtime.py`. Preserve existing NumPy-oriented interfaces and coordinate-frame naming. Add Chinese docstrings to public functions and concise Chinese comments at essential algorithm, coordinate-frame, time-scale, and unit-conversion steps; explain why a non-obvious operation is needed rather than restating the code. For user-facing Markdown responses containing formulas, use `$...$` or `$$...$$`, never `\[...\]`.

## Testing Guidelines
Place focused checks near related code, typically under `gposPy/test/` or a purpose-specific directory such as `testPCOAttitude/`. Name scripts after the behavior under test, for example `test_attitude_frame.py`. Cover nominal cases and coordinate/time edge cases, including quaternion direction, GPS versus UTC, unit conversions, and missing observations. Record the exact command and relevant output when reporting results.

## Commit & Pull Request Guidelines
Recent commits use short Chinese, imperative summaries, for example `支持导出 LEO 姿态四元数...`. Keep commits scoped to one change and avoid committing large input data or generated plots. PRs should describe the algorithmic impact, configuration/data assumptions, validation commands, and representative output plots when visualization changes. The repository rule requires commits to use author `SoulOfGnss <2120262682@qq.com>` via per-command environment variables; do not modify Git configuration.
