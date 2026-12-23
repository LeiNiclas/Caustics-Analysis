import argparse
import copy
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime

from benchmark_report import write_readable_report


CONFIG_FILE_NAME = "workflow_config.json"
LOCAL_CONFIG_FILE_NAME = "workflow_config.local.json"
REFLECTION_FLAG = "compute_reflections"


def find_config_file(start_dir=None, config_name=CONFIG_FILE_NAME):
    current = os.path.abspath(start_dir or os.path.dirname(__file__))
    while True:
        candidate = os.path.join(current, config_name)
        if os.path.isfile(candidate):
            return candidate
        parent = os.path.dirname(current)
        if parent == current:
            return os.path.join(os.path.abspath(os.path.dirname(__file__)), config_name)
        current = parent


def load_json_file(path):
    if not path or not os.path.isfile(path):
        return {}
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def merge_dicts(base, override):
    result = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = merge_dicts(result[key], value)
        else:
            result[key] = value
    return result


def load_workflow_config():
    default_config_path = find_config_file(config_name=CONFIG_FILE_NAME)
    local_config_path = find_config_file(config_name=LOCAL_CONFIG_FILE_NAME)

    config = load_json_file(default_config_path)
    local_config = load_json_file(local_config_path) if local_config_path and os.path.isfile(local_config_path) else {}
    merged = merge_dicts(config, local_config)

    project_root = os.path.dirname(default_config_path)
    if local_config:
        print(f"Workflow config: using local override {local_config_path}")
    else:
        print(f"Workflow config: using default {default_config_path}")
    paths = merged.get("paths", {})
    temp_scene_dir = os.path.join(tempfile.gettempdir(), "caustics_analysis")
    os.makedirs(temp_scene_dir, exist_ok=True)
    temp_scene_path = os.path.join(temp_scene_dir, "scene.json")

    def resolve(path_value, default=None):
        if path_value is None:
            return default
        value = str(path_value).strip()
        if value == "":
            return default
        if os.path.isabs(value):
            return os.path.normpath(value)
        return os.path.normpath(os.path.join(project_root, value))

    return {
        "project_root": project_root,
        "working_directory": resolve(paths.get("working_directory", "."), os.path.join(project_root, "build", "Debug")),
        "curve_json": resolve(paths.get("curve_json", "curve.json"), os.path.join(project_root, "curve.json")),
        "master_scene_json": resolve(paths.get("master_scene_json", "scene_master.json"), os.path.join(project_root, "scene_master.json")),
        "scene_json": resolve(paths.get("scene_json", ""), temp_scene_path),
        "renderer_exe": resolve(paths.get("renderer_exe", "build/Debug/app.exe"), os.path.join(project_root, "build", "Debug", "app.exe")),
        "obj_output": resolve(paths.get("obj_output", "build/Debug/Surface.obj"), os.path.join(project_root, "build", "Debug", "Surface.obj")),
        "combined_obj": resolve(paths.get("combined_obj", "build/Debug/caustics_mesh_combined.obj"), os.path.join(project_root, "build", "Debug", "caustics_mesh_combined.obj")),
        "pvpython": resolve(paths.get("pvpython")),
        "plugin": resolve(paths.get("plugin")),
        "primary_vti": resolve(paths.get("primary_vti", "build/Debug/caustics_primary.vtu"), os.path.join(project_root, "build", "Debug", "caustics_primary.vtu")),
        "bounce_vti": resolve(paths.get("bounce_vti", "build/Debug/caustics_bounce.vtu"), os.path.join(project_root, "build", "Debug", "caustics_bounce.vtu")),
        "reflection_vtp": resolve(paths.get("reflection_vtp", "build/Debug/caustic_reflection_points.vtp"), os.path.join(project_root, "build", "Debug", "caustic_reflection_points.vtp")),
    }


WORKFLOW_CONFIG = load_workflow_config()
PROJECT_ROOT = WORKFLOW_CONFIG["project_root"]
PYTHON_DIR = os.path.join(PROJECT_ROOT, "python")
EXTRACT_PY = os.path.join(PYTHON_DIR, "extract_caustic_meshes.py")
GENERATE_PY = os.path.join(PYTHON_DIR, "generate_surface_mesh.py")
CURVE_JSON = WORKFLOW_CONFIG["curve_json"]
MASTER_SCENE_JSON = WORKFLOW_CONFIG["master_scene_json"]
SCENE_JSON = WORKFLOW_CONFIG["scene_json"]
COMBINED_OBJ = WORKFLOW_CONFIG["combined_obj"]


try:
    from watchdog.observers import Observer
    from watchdog.events import FileSystemEventHandler
except ImportError:
    print("'watchdog' not installed. Run 'pip install watchdog'.")
    sys.exit(1)


def file_hash(path):
    with open(path, "rb") as f:
        return hashlib.md5(f.read()).hexdigest()


def find_exe(hint = None):
    candidates = [
        hint,
        WORKFLOW_CONFIG["renderer_exe"],
        os.path.join(WORKFLOW_CONFIG["working_directory"], "app.exe"),
        os.path.join(WORKFLOW_CONFIG["working_directory"], "app"),
        os.path.join(WORKFLOW_CONFIG["project_root"], "build", "Debug", "app.exe"),
        os.path.join(WORKFLOW_CONFIG["project_root"], "app.exe")
    ]
    
    for c in candidates:
        if c and os.path.isfile(c):
            return c
    
    return None


def resolve_executable(path_value):
    if not path_value:
        return None
    value = str(path_value).strip()
    if not value:
        return None
    if os.path.isfile(value):
        return value
    resolved = shutil.which(value)
    if resolved:
        return resolved
    return None


def normalize_obj_path(value):
    if not value:
        return None
    raw = str(value).strip()
    if not raw:
        return None
    if os.path.isabs(raw):
        return os.path.normcase(os.path.normpath(raw))
    return os.path.normcase(os.path.normpath(os.path.abspath(os.path.join(WORKFLOW_CONFIG["working_directory"], raw))))


class PipelineHandler(FileSystemEventHandler):
    def __init__(self, exe_path, obj_path, pvpython_path=None, plugin_path="RidgeSurface", cooldown=1.5, work_dir=None):
        self.exe_path = exe_path
        self.obj_path = obj_path
        self.pvpython_path = pvpython_path
        self.plugin_path = plugin_path
        self.work_dir = work_dir or WORKFLOW_CONFIG["working_directory"]
        self.cooldown = cooldown
        self._last_run = 0
        self._watch_files = {
            os.path.abspath(CURVE_JSON),
            os.path.abspath(MASTER_SCENE_JSON)
        }
        
        self._ignore_hash = None
        self._lock = threading.Lock()
        self._pending = False
        self._timings = []
        self._renderer_stage_timings = {}
        self._renderer_runs = []
        
    
    def on_modified(self, event):
        if event.is_directory:
            return
        
        abs_path = os.path.abspath(event.src_path)
        
        if abs_path not in self._watch_files:
            return
        
        if abs_path == os.path.abspath(MASTER_SCENE_JSON):
            try:
                if file_hash(abs_path) == self._ignore_hash:
                    return
            except OSError:
                return
        
        now = time.time()
        
        if now - self._last_run < self.cooldown:
            return
        
        self._last_run = now
        
        print(f"Change detected for file: {event.src_path}")
        self.trigger()
    
    
    def trigger(self):
        if not self._lock.acquire(blocking=False):
            print("Pipeline läuft bereits, Änderung ignoriert.")
            return
        pipeline_start = time.perf_counter()
        self._run_started_at = datetime.now().astimezone()
        self._run_started_epoch = time.time()
        self._initial_scene_config = {}
        self._curve_configuration = {}
        self._run_status = "completed"
        self._run_error = None
        self._timings = []
        self._renderer_stage_timings = {}
        self._renderer_runs = []
        self._skipped_stages = []
        try:
            self._initial_scene_config = load_json_file(MASTER_SCENE_JSON)
            self._curve_configuration = load_json_file(CURVE_JSON)
            while True:
                self._pending = False
                self.run_pipeline()
                if not self._pending:
                    break
        except Exception as e:
            self._run_status = "failed"
            self._run_error = {"type": type(e).__name__, "message": str(e)}
            import traceback
            traceback.print_exc()
        finally:
            elapsed = time.perf_counter() - pipeline_start
            self._last_run = time.time()
            try:
                self.save_benchmark_record(elapsed)
            finally:
                self._lock.release()

    def record_timing(self, stage, elapsed):
        self._timings.append({"stage": stage, "elapsed_seconds": elapsed})

    def record_skipped_stage(self, stage, reason):
        self._skipped_stages.append({"stage": stage, "reason": reason})
        if self._run_status == "completed":
            self._run_status = "incomplete"

    def run_timed_process(self, stage, command, **kwargs):
        started = time.perf_counter()
        try:
            return subprocess.run(command, **kwargs)
        finally:
            self.record_timing(stage, time.perf_counter() - started)

    def run_renderer(self, stage, arguments=None, kind="render"):
        scene = load_json_file(SCENE_JSON)
        scene_metrics = self.get_scene_metrics(scene) if kind == "render" else None
        started = time.perf_counter()
        try:
            result = subprocess.run(
                [self.exe_path, SCENE_JSON] + (arguments or []),
                cwd=self.work_dir,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace"
            )
        finally:
            elapsed = time.perf_counter() - started
            self.record_timing(stage, elapsed)

        stage_timings = {}
        renderer_metrics = {}
        for line in result.stdout.splitlines():
            if line.strip() == "Timing summary:":
                continue
            match = re.match(r"^\[timing\]\s*(.+?):\s*([0-9]+(?:\.[0-9]+)?)\s*ms\s*$", line)
            if match:
                stage_name = match.group(1)
                stage_seconds = float(match.group(2)) / 1000.0
                stage_timings[stage_name] = stage_seconds
                self._renderer_stage_timings.setdefault(stage_name, []).append(stage_seconds)
            elif line:
                print(line)
                reflection_match = re.search(
                    r"Reflected rays hitting the caustics mesh:\s*(\d+)", line
                )
                if reflection_match:
                    renderer_metrics["reflected_rays_hitting_mesh"] = int(reflection_match.group(1))
        if result.stderr:
            sys.stderr.write(result.stderr)
        self._renderer_runs.append({
            "stage": stage,
            "kind": kind,
            "elapsed_seconds": elapsed,
            "return_code": result.returncode,
            "scene_metrics": scene_metrics,
            "nominal_primary_rays_per_second": (
                scene_metrics["nominal_primary_rays_per_run"] / elapsed
                if scene_metrics
                and scene_metrics["nominal_primary_rays_per_run"] is not None
                and elapsed > 0 else None
            ),
            "renderer_stage_timings_seconds": stage_timings,
            "renderer_output_metrics": renderer_metrics
        })
        if result.returncode != 0:
            self._run_status = "failed"
        return result

    @staticmethod
    def get_scene_metrics(scene):
        grid = scene.get("grid", {}) or {}
        resolution = grid.get("resolution", {}) or {}
        grid_dimensions = {axis: resolution.get(axis) for axis in "xyz"}
        grid_values = [grid_dimensions[axis] for axis in "xyz"]
        grid_cell_count = (
            grid_values[0] * grid_values[1] * grid_values[2]
            if all(isinstance(value, int) and value > 0 for value in grid_values)
            else None
        )

        sphere_lights = scene.get("sphereLights", {}) or {}
        line_lights = scene.get("lineLights", {}) or {}
        if line_lights.get("enabled", False):
            light_count = line_lights.get("count", 1)
            resolution_x = line_lights.get("resolutionX", 512)
            resolution_y = line_lights.get("resolutionY", 512)
            rays_per_light = resolution_x * resolution_y
            light_settings = {
                "mode": "line",
                "count": light_count,
                "resolution_per_light": [resolution_x, resolution_y],
                "start": line_lights.get("start"),
                "end": line_lights.get("end"),
                "direction": scene.get("lightDirection", {"x": 0.0, "y": 0.0, "z": 0.0})
            }
        elif sphere_lights.get("enabled", False):
            light_count = sphere_lights.get("count", 16)
            rays_per_light = 100 * 100
            light_settings = {
                "mode": "sphere",
                "count": light_count,
                "resolution_per_light": [100, 100],
                "direction": "toward origin (fixed)"
            }
        else:
            lights = scene.get("lights", []) or []
            light_count = len(lights)
            light_settings = {
                "mode": "configured",
                "count": light_count,
                "direction": scene.get("lightDirection", {"x": 0.0, "y": 0.0, "z": 0.0}),
                "resolutions": [
                    [light.get("resolutionX"), light.get("resolutionY")]
                    for light in lights
                ]
            }
            ray_counts = [
                light.get("resolutionX", 0) * light.get("resolutionY", 0)
                for light in lights
                if isinstance(light.get("resolutionX", 0), int)
                and isinstance(light.get("resolutionY", 0), int)
            ]
            rays_per_light = sum(ray_counts) if len(ray_counts) == light_count else None

        return {
            "implicit_surface": scene.get("implicitSurface", {}),
            "grid_origin": grid.get("origin"),
            "grid_size": grid.get("size"),
            "grid_resolution": grid_dimensions,
            "grid_cell_count": grid_cell_count,
            "light_settings": light_settings,
            "nominal_primary_rays_per_run": (
                light_count * rays_per_light if rays_per_light is not None else None
            ),
            "compute_reflections": scene.get(REFLECTION_FLAG, False),
            "mesh_instances": scene.get("meshes", [])
        }

    def get_build_metadata(self):
        cache_path = os.path.join(PROJECT_ROOT, "build", "CMakeCache.txt")
        cache_values = {}
        if os.path.isfile(cache_path):
            with open(cache_path, "r", encoding="utf-8", errors="replace") as cache_file:
                for line in cache_file:
                    if line.startswith(("CMAKE_GENERATOR:", "CMAKE_CXX_COMPILER:", "CMAKE_CUDA_COMPILER:")):
                        key, value = line.rstrip().split("=", 1)
                        cache_values[key.split(":", 1)[0]] = value

        renderer_hash = None
        if self.exe_path and os.path.isfile(self.exe_path):
            digest = hashlib.sha256()
            with open(self.exe_path, "rb") as renderer_file:
                for block in iter(lambda: renderer_file.read(1024 * 1024), b""):
                    digest.update(block)
            renderer_hash = digest.hexdigest()

        return {
            "renderer_executable": self.exe_path,
            "renderer_sha256": renderer_hash,
            "build_configuration": os.path.basename(os.path.normpath(self.work_dir)),
            "cmake_generator": cache_values.get("CMAKE_GENERATOR"),
            "cxx_compiler": cache_values.get("CMAKE_CXX_COMPILER"),
            "cuda_compiler": cache_values.get("CMAKE_CUDA_COMPILER"),
            "python_version": sys.version,
            "pvpython_executable": self.pvpython_path,
            "paraview_plugin": self.plugin_path
        }

    @staticmethod
    def get_gpu_metadata():
        command = [
            "nvidia-smi",
            "--query-gpu=name,driver_version",
            "--format=csv,noheader"
        ]
        try:
            result = subprocess.run(
                command,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=5,
                check=False
            )
        except FileNotFoundError as error:
            return {"detection": "nvidia-smi", "status": "unavailable", "error": str(error)}
        except subprocess.TimeoutExpired as error:
            return {"detection": "nvidia-smi", "status": "timed_out", "error": str(error)}

        if result.returncode != 0:
            return {
                "detection": "nvidia-smi",
                "status": "failed",
                "error": result.stderr.strip(),
                "return_code": result.returncode
            }

        devices = []
        for line in result.stdout.splitlines():
            fields = [field.strip() for field in line.split(",", 1)]
            if fields and fields[0]:
                devices.append({
                    "name": fields[0],
                    "driver_version": fields[1] if len(fields) > 1 else None
                })
        return {"detection": "nvidia-smi", "status": "available", "devices": devices}

    def get_output_artifacts(self):
        preview = self._initial_scene_config.get("implicitSurface", {}).get("preview", {})
        paths = [
            os.path.join(self.work_dir, "caustics_primary.vtu"),
            os.path.join(self.work_dir, "caustics_bounce.vtu"),
            os.path.join(self.work_dir, "caustic_reflection_points.vtp"),
            os.path.join(self.work_dir, "caustic_ray_paths.vtp"),
            os.path.join(self.work_dir, "caustic_light_to_reflection_paths.vtp"),
            os.path.join(self.work_dir, "caustic_reflection_paths.vtp"),
            self.obj_path if os.path.isabs(self.obj_path) else os.path.join(self.work_dir, self.obj_path),
            COMBINED_OBJ if os.path.isabs(COMBINED_OBJ) else os.path.join(self.work_dir, COMBINED_OBJ)
        ]
        paths.extend(
            os.path.join(self.work_dir, f"caustics_{grid}_octant_{octant}.vtu")
            for grid in ("primary", "bounce")
            for octant in range(1, 9)
        )
        preview_path = preview.get("output")
        if preview_path:
            paths.append(
                preview_path if os.path.isabs(preview_path)
                else os.path.join(self.work_dir, preview_path)
            )
    
        artifacts = []
        seen = set()
        for path in paths:
            if not path:
                continue
            normalized = os.path.normcase(os.path.abspath(path))
            if normalized in seen:
                continue
            seen.add(normalized)
            if not os.path.isfile(path):
                continue
            stat = os.stat(path)
            artifacts.append({
                "path": os.path.abspath(path),
                "size_bytes": stat.st_size,
                "modified_at": datetime.fromtimestamp(stat.st_mtime).astimezone().isoformat(),
                "modified_during_pipeline_run": stat.st_mtime >= self._run_started_epoch
            })
        return artifacts

    def save_benchmark_record(self, elapsed):
        finished_at = datetime.now().astimezone()
        started_scene_metrics = self.get_scene_metrics(self._initial_scene_config)
        rendered_runs = [
            run for run in self._renderer_runs if run["kind"] == "render"
        ]
        total_rays_attempted = sum(
            run["scene_metrics"]["nominal_primary_rays_per_run"] or 0
            for run in rendered_runs
        )
        total_rays_completed = sum(
            run["scene_metrics"]["nominal_primary_rays_per_run"] or 0
            for run in rendered_runs
            if run["return_code"] == 0
        )
        successful_renderer_seconds = sum(
            run["elapsed_seconds"] for run in rendered_runs if run["return_code"] == 0
        )

        renderer_stage_totals = []
        for stage, durations in self._renderer_stage_timings.items():
            renderer_stage_totals.append({
                "stage": stage,
                "run_count": len(durations),
                "total_seconds": sum(durations),
                "mean_seconds": sum(durations) / len(durations),
                "min_seconds": min(durations),
                "max_seconds": max(durations)
            })

        record = {
            "schema_version": 1,
            "run": {
                "started_at": self._run_started_at.isoformat(),
                "finished_at": finished_at.isoformat(),
                "elapsed_seconds": elapsed,
                "status": self._run_status,
                "error": self._run_error
            },
            "machine": {
                "hostname": platform.node(),
                "operating_system": platform.platform(),
                "architecture": platform.machine(),
                "processor": platform.processor(),
                "logical_cpu_count": os.cpu_count(),
                "gpus": self.get_gpu_metadata()
            },
            "software": self.get_build_metadata(),
            "experiment": {
                "master_scene_file": MASTER_SCENE_JSON,
                "scene_configuration": self._initial_scene_config,
                "curve_configuration_file": CURVE_JSON,
                "curve_configuration": self._curve_configuration,
                "configured_scene_metrics": started_scene_metrics,
                "use_octant_splitting": self._initial_scene_config.get("use_octant_splitting", False),
                "configured_octant_count": (
                    8 if self._initial_scene_config.get("use_octant_splitting", False) else 1
                ),
                "renderer_run_count": len(rendered_runs),
                "successful_renderer_run_count": sum(
                    1 for run in rendered_runs if run["return_code"] == 0
                ),
                "nominal_primary_rays_attempted": total_rays_attempted,
                "nominal_primary_rays_completed": total_rays_completed,
                "nominal_primary_rays_per_successful_renderer_second": (
                    total_rays_completed / successful_renderer_seconds
                    if successful_renderer_seconds > 0 else None
                )
            },
            "timings": {
                "pipeline_stages": self._timings,
                "renderer_stage_totals": renderer_stage_totals,
                "renderer_runs": self._renderer_runs,
                "skipped_stages": self._skipped_stages
            },
            "output_artifacts": self.get_output_artifacts()
        }

        output_path = os.path.join(self.work_dir, "benchmark_timings.jsonl")
        os.makedirs(self.work_dir, exist_ok=True)
        with open(output_path, "a", encoding="utf-8") as output_file:
            json.dump(record, output_file, separators=(",", ":"), ensure_ascii=False)
            output_file.write("\n")
        summary_path = write_readable_report(output_path)
        report_path = write_readable_report(output_path, record)
        print(f"Benchmark records saved to: {output_path}")
        print(f"All-runs benchmark summary: {summary_path}")
        print(f"Surface/parameter report: {report_path}")
    
    def generate_octant_scenes(self):
        with open(MASTER_SCENE_JSON) as f:
            master = json.load(f)
        
        grid = master["grid"]
        origin = grid["origin"]
        size = grid["size"]
        res = grid["resolution"]
        
        half_size = {axis: size[axis] / 2.0 for axis in "xyz"}
        half_res = {axis: res[axis] // 2 for axis in "xyz"}
        
        scenes = []
        
        for octant in range(8):
            x_bit = octant & 1
            y_bit = (octant >> 1) & 1
            z_bit = (octant >> 2) & 1
            
            octant_origin = {
                "x": origin["x"] + x_bit * half_size["x"],
                "y": origin["y"] + y_bit * half_size["y"],
                "z": origin["z"] + z_bit * half_size["z"]
            }
            
            scene = copy.deepcopy(master)
            scene[REFLECTION_FLAG] = False
            for mesh in scene.get("meshes", []):
                mesh["isCausticsMesh"] = False
            scene["grid"]["origin"] = octant_origin
            scene["grid"]["size"] = half_size
            scene["grid"]["resolution"] = half_res
            
            scenes.append(scene)
        
        return scenes

    
    def run_single_scene(self):
        with open(MASTER_SCENE_JSON) as f:
            master = json.load(f)

        print("Rendering single scene (no octant splitting)...")

        with open(SCENE_JSON, "w") as f:
            json.dump(master, f, indent=4)

        result = self.run_renderer("Renderer (single scene)")

        if result.returncode != 0:
            self._run_status = "failed"
            print(f"Renderer exited with code {result.returncode}.")

        print("Pipeline done. Waiting for changes...")
        
    
    def generate_implicit_preview(self, master):
        implicit_surface = master.get("implicitSurface", {})
        preview = implicit_surface.get("preview", {})
        if not preview.get("enabled", True):
            self.record_skipped_stage("Implicit-surface preview", "Preview is disabled in the scene configuration.")
            return True

        print("Generating implicit surface preview...")
        with open(SCENE_JSON, "w") as f:
            json.dump(master, f, indent=4)

        result = self.run_renderer(
            "Implicit-surface preview",
            arguments=["--preview-only"],
            kind="preview"
        )
        if result.returncode != 0:
            self._run_status = "failed"
            print(f"Implicit surface preview generation failed with code {result.returncode}.")
            return False
        return True

    
    def run_pipeline(self):
        with open(MASTER_SCENE_JSON) as f:
            master = json.load(f)
        
        if master.get(REFLECTION_FLAG, False):
            if self.exe_path and os.path.isfile(self.exe_path):
                if not self.generate_implicit_preview(master):
                    return
                self.run_reflection_stage(master)
            else:
                self.record_skipped_stage("Reflection renderer", "Renderer executable was not found.")
            return
        
        if (os.path.exists(CURVE_JSON)):
            print(f"Step 1/2: Generating mesh...")
            
            result = self.run_timed_process(
                "Surface mesh generation",
                [sys.executable, GENERATE_PY, CURVE_JSON, self.obj_path],
                cwd=self.work_dir,
                capture_output=False
            )
            
            if result.returncode != 0:
                self._run_status = "failed"
                print("ERROR: generate_mesh.py failed.")
                return
        else:
            print(f"{CURVE_JSON} not found, skipping mesh generation.")
            self.record_skipped_stage("Surface mesh generation", "Curve JSON file was not found.")
        
        
        if not (self.exe_path and os.path.isfile(self.exe_path)):
            print("No renderer executable found, skipping renderer step.")
            self.record_skipped_stage("Renderer", "Renderer executable was not found.")
            return

        if not self.generate_implicit_preview(master):
            return

        use_octant_splitting = master.get("use_octant_splitting", False)
        
        if not use_octant_splitting:
            self.run_single_scene()
            return
        
        scene_generation_start = time.perf_counter()
        octant_scenes = self.generate_octant_scenes()
        self.record_timing("Octant scene generation", time.perf_counter() - scene_generation_start)
        
        for i, scene in enumerate(octant_scenes, start=1):
            print(f"Rendering octant {i}/8...")
            
            with open(SCENE_JSON, "w") as f:
                json.dump(scene, f, indent=4)
            
            result = self.run_renderer(f"Renderer (octant {i}/8)")
            
            if result.returncode != 0:
                print(f"Renderer exited with code {result.returncode} for octant {i}.")
                continue
                
            for grid_name in ("primary", "bounce"):
                src = os.path.join(self.work_dir, f"caustics_{grid_name}.vtu")
                dst = os.path.join(self.work_dir, f"caustics_{grid_name}_octant_{i}.vtu")
                
                if os.path.exists(src):
                    os.replace(src, dst)

        self.extract_and_retrigger()
        
        print("Pipeline done. Waiting for changes...")
    
    
    def write_master(self, master, ignore=False):
        with open(MASTER_SCENE_JSON, "w") as f:
            json.dump(master, f, indent=4)
        if ignore:
            self._ignore_hash = file_hash(MASTER_SCENE_JSON)

    def run_reflection_stage(self, master):
        print("Stage 2: Rendering with reflection points...")
        self.run_single_scene()
        master[REFLECTION_FLAG] = False
        for m in master["meshes"]:
            if normalize_obj_path(m.get("objPath")) == normalize_obj_path(COMBINED_OBJ):
                m["isCausticsMesh"] = False
        self.write_master(master, ignore=True)

    def extract_and_retrigger(self):
        pvpython_path = resolve_executable(self.pvpython_path)
        if not pvpython_path:
            print("No valid pvpython found. Skipping mesh extraction. Set 'pvpython' in workflow_config.local.json to enable ParaView export.")
            self.record_skipped_stage("Caustic mesh extraction", "A valid pvpython executable was not configured.")
            return

        if not self.plugin_path:
            print("No plugin path configured. Skipping mesh extraction.")
            self.record_skipped_stage("Caustic mesh extraction", "No ParaView plugin path was configured.")
            return

        if not os.path.exists(self.plugin_path):
            print(f"Plugin not found: {self.plugin_path}. Skipping mesh extraction.")
            self.record_skipped_stage("Caustic mesh extraction", "ParaView plugin was not found.")
            return

        with open(MASTER_SCENE_JSON) as f:
            master = json.load(f)

        print("Extracting + combining caustic meshes...")
        result = self.run_timed_process(
            "Caustic mesh extraction and combining",
            [
                pvpython_path, EXTRACT_PY,
                "--factor", str(master.get("caustic_threshold_factor", 0.25)),
                "--plugin", self.plugin_path,
                "--out", COMBINED_OBJ
            ],
            cwd=self.work_dir
        )
        if result.returncode != 0:
            self._run_status = "failed"
            print("ERROR: mesh extraction failed.")
            return

        for m in master["meshes"]:
            if normalize_obj_path(m.get("objPath")) == normalize_obj_path(COMBINED_OBJ):
                m["isCausticsMesh"] = True

        master[REFLECTION_FLAG] = True
        self.write_master(master, ignore=True)
        self._pending = True


def main():
    parser = argparse.ArgumentParser(description="Auto-pipeline watcher")
    parser.add_argument("--exe", default=WORKFLOW_CONFIG["renderer_exe"], help="Path to compiled app.exe")
    parser.add_argument("--obj", default=WORKFLOW_CONFIG["obj_output"], help="Output OBJ path")
    parser.add_argument("--watch-dir", default=WORKFLOW_CONFIG["working_directory"], help="Directory to watch")
    parser.add_argument("--pvpython", default=WORKFLOW_CONFIG["pvpython"], help="Path to pvpython.exe")
    parser.add_argument("--plugin", default=WORKFLOW_CONFIG["plugin"], help="RidgeSurface plugin name or path")
    args = parser.parse_args()
    
    exe = find_exe(args.exe)
    
    if exe:
        print(f"Renderer: {exe}")
    else:
        print("No renderer found")
    
    handler = PipelineHandler(
        exe_path=exe,
        obj_path=args.obj,
        pvpython_path=args.pvpython,
        plugin_path=args.plugin,
        work_dir=WORKFLOW_CONFIG["working_directory"]
    )
    
    watch_dir = os.path.abspath(args.watch_dir)
    observer = Observer()
    observer.schedule(handler, watch_dir, recursive=False)
    observer.start()
    
    print(f"Watching: {watch_dir}")
    print(f"Files: {CURVE_JSON}, {SCENE_JSON}")
    
    handler.trigger()
    
    try:
        while True:
            time.sleep(0.5)
    except KeyboardInterrupt:
        print("\nfile_watcher stopped.")
        observer.stop()
    
    observer.join()


if __name__ == "__main__":
    main()