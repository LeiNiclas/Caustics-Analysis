import json
import os
import re
from datetime import datetime


def _seconds(value):
    return f"{value:.3f}" if isinstance(value, (int, float)) else "n/a"


def _count(value):
    return f"{value:,}" if isinstance(value, int) else "n/a"


def _size(value):
    if value >= 1024 * 1024:
        return f"{value / (1024 * 1024):.2f} MiB"
    if value >= 1024:
        return f"{value / 1024:.1f} KiB"
    return f"{value} B"


def _surface(record):
    surface = _surface_configuration(record)
    name = surface.get("type", "unknown")
    parameters = [
        f"{key}={value}"
        for key, value in surface.items()
        if key not in ("type", "preview")
    ]
    return name + (f" ({', '.join(parameters)})" if parameters else "")


def _surface_configuration(record):
    return record.get("experiment", {}).get("configured_scene_metrics", {}).get("implicit_surface", {})


def _safe_filename_part(value):
    return re.sub(r"[^A-Za-z0-9._-]+", "_", str(value)).strip("._-").lower() or "unknown"


def _parameter_filename_part(value):
    if value is None:
        return "na"
    try:
        return f"{float(value):.2f}"
    except (TypeError, ValueError):
        return _safe_filename_part(value)


def _report_group(record):
    surface = _surface_configuration(record)
    name = _safe_filename_part(surface.get("type", "unknown"))
    param0 = _parameter_filename_part(surface.get("param0"))
    param1 = _parameter_filename_part(surface.get("param1"))
    return name, param0, param1


def _grid(metrics):
    resolution = metrics.get("grid_resolution", {})
    dimensions = [resolution.get(axis) for axis in "xyz"]
    return " x ".join(str(value) for value in dimensions) if all(value is not None for value in dimensions) else "n/a"


def _stage_total(record, name):
    for stage in record.get("timings", {}).get("renderer_stage_totals", []):
        if stage.get("stage") == name:
            return stage.get("total_seconds")
    return None


def _pipeline_total(record, prefix):
    durations = [
        stage.get("elapsed_seconds", 0.0)
        for stage in record.get("timings", {}).get("pipeline_stages", [])
        if stage.get("stage", "").startswith(prefix)
    ]
    return sum(durations) if durations else None


def _gpu_name(record):
    devices = record.get("machine", {}).get("gpus", {}).get("devices", [])
    return ", ".join(device.get("name", "unknown") for device in devices) or "not detected"


def _markdown_cell(value):
    return str(value).replace("|", r"\|").replace("\n", " ")


def _curve_description(curve):
    if not curve:
        return "not recorded"
    parts = []
    if "controlPoints" in curve:
        parts.append(f"{len(curve['controlPoints'])} control points")
    for key in ("resolution", "tension", "yStart", "yEnd"):
        if key in curve:
            parts.append(f"{key}={curve[key]}")
    return ", ".join(parts) or "configured"


def _artifact_groups(record):
    groups = {}
    for artifact in record.get("output_artifacts", []):
        if not artifact.get("modified_during_pipeline_run", False):
            continue
        name = os.path.basename(artifact.get("path", ""))
        match = re.fullmatch(r"caustics_(primary|bounce)_octant_\d+\.vtu", name)
        group_name = f"{match.group(1).capitalize()} octant grids" if match else name
        group = groups.setdefault(group_name, {"count": 0, "bytes": 0})
        group["count"] += 1
        group["bytes"] += artifact.get("size_bytes", 0)
    return groups


def _render_run(record, index):
    run = record.get("run", {})
    experiment = record.get("experiment", {})
    metrics = experiment.get("configured_scene_metrics", {})
    config = experiment.get("scene_configuration", {})
    grid_cells = metrics.get("grid_cell_count")
    grid_label = _grid(metrics)
    light_settings = metrics.get("light_settings", {})
    resolutions = light_settings.get("resolutions", [])
    ray_resolution = ", ".join(
        f"{size[0]} x {size[1]}" for size in resolutions if len(size) == 2
    ) or (
        f"{light_settings['resolution_per_light'][0]} x {light_settings['resolution_per_light'][1]} per light"
        if light_settings.get("mode") in ("line", "sphere") else "n/a"
    )
    line_description = ""
    if light_settings.get("mode") == "line":
        start = light_settings.get("start")
        end = light_settings.get("end")
        line_description = (
            f"{start} to {end}" if start is not None and end is not None else "configured"
        )
    direction = light_settings.get("direction")
    if isinstance(direction, dict):
        direction_values = [direction.get(axis, 0.0) for axis in "xyz"]
        if all(value == 0 for value in direction_values):
            direction_description = "toward origin (zero/default)"
        else:
            direction_description = str(direction)
    else:
        direction_description = direction or "toward origin (zero/default)"
    surface = metrics.get("implicit_surface", {})
    scene_grid = config.get("grid", {})
    scene_resolution = scene_grid.get("resolution", {})
    octant_dimensions = [scene_resolution.get(axis) for axis in "xyz"]
    octant_count = experiment.get("configured_octant_count", 1)
    if experiment.get("use_octant_splitting", False):
        octant_dimensions = [
            dimension // 2 if isinstance(dimension, int) else None
            for dimension in octant_dimensions
        ]
    octant_grid = (
        " x ".join(str(value) for value in octant_dimensions)
        if all(value is not None for value in octant_dimensions) else "n/a"
    )
    light_detail_rows = [
        f"| Light direction | {_markdown_cell(direction_description)} |"
    ]
    if line_description:
        light_detail_rows.append(
            f"| Line light positions | {_markdown_cell(line_description)} |"
        )

    lines = [
        f"## Run {index}: {_markdown_cell(_surface(record))}",
        "",
        f"- **Started:** {run.get('started_at', 'unknown')}  ",
        f"- **Status / wall time:** {run.get('status', 'unknown')} / {_seconds(run.get('elapsed_seconds'))} s  ",
        f"- **Machine:** {_markdown_cell(record.get('machine', {}).get('hostname', 'unknown'))}; "
        f"{_markdown_cell(record.get('machine', {}).get('operating_system', 'unknown'))}  ",
        f"- **CPU / GPU:** {_markdown_cell(record.get('machine', {}).get('processor', 'unknown'))}; "
        f"{_markdown_cell(_gpu_name(record))}  ",
        f"- **Build:** {_markdown_cell(record.get('software', {}).get('build_configuration', 'unknown'))}; "
        f"{_markdown_cell(record.get('software', {}).get('cmake_generator', 'unknown'))}  ",
        f"- **Surface mesh input:** {_markdown_cell(_curve_description(experiment.get('curve_configuration', {})))}",
        "",
        "### Experiment settings",
        "",
        "| Measure | Value |",
        "|---|---:|",
        f"| Implicit surface | {_markdown_cell(_surface(record))} |",
        f"| Grid resolution / cells | {grid_label} / {_count(grid_cells)} |",
        f"| Octant splitting | {'yes' if experiment.get('use_octant_splitting') else 'no'} "
        f"({octant_count} configured); octant grid {octant_grid} |",
        f"| Lights / image resolution | {_count(light_settings.get('count'))} / {_markdown_cell(ray_resolution)} |",
        *light_detail_rows,
        f"| Nominal primary rays per renderer run | {_count(metrics.get('nominal_primary_rays_per_run'))} |",
        f"| Completed renderer runs | {_count(experiment.get('successful_renderer_run_count'))} / "
        f"{_count(experiment.get('renderer_run_count'))} |",
        f"| Nominal primary rays completed | {_count(experiment.get('nominal_primary_rays_completed'))} |",
        "",
        "### Pipeline timings",
        "",
        "| Stage | Elapsed (s) |",
        "|---|---:|"
    ]

    for stage in record.get("timings", {}).get("pipeline_stages", []):
        lines.append(
            f"| {_markdown_cell(stage.get('stage', 'unknown'))} | "
            f"{_seconds(stage.get('elapsed_seconds'))} |"
        )

    lines.extend([
        "",
        "### Renderer stage timings",
        "",
        "Times are summed across renderer invocations; these nested stages are not additive to pipeline wall time.",
        "",
        "| Stage | Runs | Total (s) | Mean (s) | Min (s) | Max (s) |",
        "|---|---:|---:|---:|---:|---:|"
    ])
    for stage in record.get("timings", {}).get("renderer_stage_totals", []):
        lines.append(
            f"| {_markdown_cell(stage.get('stage', 'unknown'))} | "
            f"{_count(stage.get('run_count'))} | {_seconds(stage.get('total_seconds'))} | "
            f"{_seconds(stage.get('mean_seconds'))} | {_seconds(stage.get('min_seconds'))} | "
            f"{_seconds(stage.get('max_seconds'))} |"
        )

    lines.extend([
        "",
        "### Renderer invocations",
        "",
        "Nominal rays/s divides configured primary rays by whole-process wall time; it is not GPU-kernel throughput.",
        "",
        "| Invocation | Type | Grid | Cells | Rays | Wall (s) | Nominal rays/s | Result | Reflection hits |",
        "|---|---|---:|---:|---:|---:|---:|---|---:|"
    ])
    for renderer_run in record.get("timings", {}).get("renderer_runs", []):
        run_metrics = renderer_run.get("scene_metrics") or {}
        output_metrics = renderer_run.get("renderer_output_metrics", {})
        lines.append(
            f"| {_markdown_cell(renderer_run.get('stage', 'unknown'))} | "
            f"{_markdown_cell(renderer_run.get('kind', 'unknown'))} | "
            f"{_grid(run_metrics) if run_metrics else 'n/a'} | "
            f"{_count(run_metrics.get('grid_cell_count'))} | "
            f"{_count(run_metrics.get('nominal_primary_rays_per_run'))} | "
            f"{_seconds(renderer_run.get('elapsed_seconds'))} | "
            f"{_count(round(renderer_run['nominal_primary_rays_per_second'])) if renderer_run.get('nominal_primary_rays_per_second') is not None else 'n/a'} | "
            f"{'ok' if renderer_run.get('return_code') == 0 else 'failed'} | "
            f"{_count(output_metrics.get('reflected_rays_hitting_mesh'))} |"
        )

    artifact_groups = _artifact_groups(record)
    if artifact_groups:
        lines.extend([
            "",
            "### Output sizes",
            "",
            "Only artifacts modified during this run are listed. Octant grids are grouped by field.",
            "",
            "| Artifact | Files | Total size |",
            "|---|---:|---:|"
        ])
        for name, group in artifact_groups.items():
            lines.append(
                f"| {_markdown_cell(name)} | {_count(group['count'])} | {_size(group['bytes'])} |"
            )

    if record.get("run", {}).get("error"):
        error = record["run"]["error"]
        lines.extend([
            "",
            "### Error",
            "",
            f"`{_markdown_cell(error.get('type', 'Error'))}`: {_markdown_cell(error.get('message', ''))}"
        ])

    lines.append("")
    return lines


def write_readable_report(jsonl_path, surface_record=None):
    with open(jsonl_path, "r", encoding="utf-8") as source:
        records = [json.loads(line) for line in source if line.strip()]

    if surface_record is None:
        report_title = "# Benchmark timings"
        report_filename = os.path.splitext(os.path.basename(jsonl_path))[0] + ".md"
    else:
        group = _report_group(surface_record)
        records = [record for record in records if _report_group(record) == group]
        report_title = (
            f"# Benchmark timings: {group[0]} "
            f"(p0={group[1]}, p1={group[2]})"
        )
        report_filename = (
            f"{os.path.splitext(os.path.basename(jsonl_path))[0]}_"
            f"{group[0]}_p0-{group[1]}_p1-{group[2]}.md"
        )

    lines = [
        report_title,
        "",
        f"Generated: {datetime.now().astimezone().isoformat()}",
        "",
        f"Detailed records are preserved in `{os.path.basename(jsonl_path)}`.",
        "",
        "## Run overview",
        "",
        "| # | Started | Status | Surface | Grid | Split | Runs | Rays/run | Wall (s) | Ray trace (s) | VTK export (s) | Extraction (s) | GPU |",
        "|---:|---|---|---|---:|---|---:|---:|---:|---:|---:|---:|---|"
    ]

    for index, record in enumerate(records, start=1):
        experiment = record.get("experiment", {})
        metrics = experiment.get("configured_scene_metrics", {})
        lines.append(
            f"| {index} | {_markdown_cell(record.get('run', {}).get('started_at', 'unknown'))} | "
            f"{_markdown_cell(record.get('run', {}).get('status', 'unknown'))} | "
            f"{_markdown_cell(_surface(record))} | {_grid(metrics)} | "
            f"{'8 octants' if experiment.get('use_octant_splitting') else 'no'} | "
            f"{_count(experiment.get('renderer_run_count'))} | "
            f"{_count(metrics.get('nominal_primary_rays_per_run'))} | "
            f"{_seconds(record.get('run', {}).get('elapsed_seconds'))} | "
            f"{_seconds(_stage_total(record, 'Ray tracing across all lights'))} | "
            f"{_seconds(_stage_total(record, 'VTK export'))} | "
            f"{_seconds(_pipeline_total(record, 'Caustic mesh extraction'))} | "
            f"{_markdown_cell(_gpu_name(record))} |"
        )

    if not records:
        lines.append("| No runs recorded yet. | | | | | | | | | | | | |")

    lines.extend(["", "## Run details", ""])
    for index, record in enumerate(records, start=1):
        lines.extend(_render_run(record, index))

    report_path = os.path.join(os.path.dirname(jsonl_path), report_filename)
    with open(report_path, "w", encoding="utf-8", newline="\n") as report:
        report.write("\n".join(lines))
    return report_path
