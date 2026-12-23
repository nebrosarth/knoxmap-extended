"""Export elevation nodes from local GeoTIFFs for an existing KnoxMap project."""
from __future__ import annotations

import argparse
from pathlib import Path
import sys

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from knoxdata.viewpoint_dem import project_geometry, sample, STEP  # noqa: E402
from tools.terrain_source import project_origin  # noqa: E402


def export_heights(project: Path, dem_dir: Path, output: Path, step: int = STEP):
    proj, _ = project_geometry(project)
    values, used = sample(proj, dem_dir, step)
    origin = project_origin(str(project))
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("wb") as handle:
        np.savez_compressed(handle, elevation=values, world_origin=np.array(origin, dtype=np.int64),
                            step=np.int32(step), map_size=np.array((proj.width, proj.height)),
                            sources=np.array(used))
    print(f"{values.shape[1]} x {values.shape[0]} nodes, world origin {origin}")
    print(f"DEM range: {values.min():.1f} to {values.max():.1f} m; {len(used)} source files")
    return values, origin


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    parser.add_argument("dem_dir", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--step", type=int, default=STEP)
    args = parser.parse_args()
    export_heights(args.project, args.dem_dir, args.output, args.step)


if __name__ == "__main__":
    main()
