"""Measure local bank audio and optionally store durations in the configured database."""

import argparse
import asyncio
import re
import shutil
import subprocess
from math import ceil, isfinite
from pathlib import Path

from sqlalchemy import select

from backend.app.database import SessionLocal
from backend.app.models.task import TaskMaterial


def measure_duration(probe: str, file_path: Path) -> int:
    if Path(probe).name == "ffprobe":
        command = [
            probe,
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "csv=p=0",
            str(file_path),
        ]
    else:
        command = [probe, str(file_path)]
    result = subprocess.run(
        command, capture_output=True, text=True, timeout=15, check=True
    )
    if Path(probe).name == "ffprobe":
        duration = float(result.stdout.strip())
    else:
        match = re.search(r"estimated duration:\s+([0-9.]+) sec", result.stdout)
        if match is None:
            raise ValueError("Missing duration")
        duration = float(match[1])
    if not isfinite(duration) or duration <= 0:
        raise ValueError("Invalid duration")
    return ceil(duration)


async def update_durations(project_root: Path, *, apply: bool) -> None:
    probe = shutil.which("ffprobe") or shutil.which("afinfo")
    if probe is None:
        raise SystemExit("Install ffprobe or use afinfo on macOS")
    media_root = (project_root / "media").resolve()
    measured: dict[Path, int] = {}
    failures: dict[Path, str] = {}
    updated = skipped = unchanged = 0
    async with SessionLocal() as db:
        materials = await db.scalars(
            select(TaskMaterial).where(TaskMaterial.material_type == "audio")
        )
        for material in materials:
            if not material.file_path:
                skipped += 1
                continue
            path = (project_root / material.file_path).resolve()
            if not path.is_relative_to(media_root) or not path.is_file():
                skipped += 1
                continue
            if path not in measured and path not in failures:
                try:
                    measured[path] = await asyncio.to_thread(
                        measure_duration, probe, path
                    )
                except (OSError, ValueError, subprocess.SubprocessError) as error:
                    failures[path] = str(error)
            if path in failures:
                skipped += 1
                continue
            seconds = measured[path]
            if material.duration_seconds == seconds:
                unchanged += 1
                continue
            if apply:
                material.duration_seconds = seconds
            updated += 1
        if apply:
            await db.commit()
    action = "Updated" if apply else "Would update"
    print(
        f"{action} {updated}; unchanged {unchanged}; skipped {skipped} missing or unreadable files"
    )
    for path, error in failures.items():
        print(f"Could not measure {path}: {error}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--project-root", type=Path, default=Path(__file__).resolve().parents[1]
    )
    parser.add_argument(
        "--apply", action="store_true", help="Save measured values to the database"
    )
    args = parser.parse_args()
    asyncio.run(update_durations(args.project_root.resolve(), apply=args.apply))


if __name__ == "__main__":
    main()
