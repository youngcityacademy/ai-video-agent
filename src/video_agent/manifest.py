"""Build and persist the JSON manifest for one scan job."""

from __future__ import annotations

import json
import secrets
from datetime import datetime
from pathlib import Path


def new_job_id(now: datetime | None = None) -> str:
    moment = now or datetime.now()
    return f"{moment:%Y%m%d-%H%M%S}-{secrets.token_hex(3)}"


def build_manifest(
    *,
    job_id: str,
    input_directory: str,
    recursive: bool,
    ffmpeg_info: dict[str, str],
    ffprobe_info: dict[str, str],
    discovered_files: int,
    videos: list[dict[str, object]],
    failures: list[dict[str, object]],
) -> dict[str, object]:
    """Assemble the manifest document; failures are always kept."""

    return {
        "job_id": job_id,
        "timestamp": datetime.now().astimezone().isoformat(timespec="seconds"),
        "input_directory": input_directory,
        "recursive": recursive,
        "tools": {"ffmpeg": ffmpeg_info, "ffprobe": ffprobe_info},
        "summary": {
            "discovered_files": discovered_files,
            "successful_scans": len(videos),
            "failed_scans": len(failures),
        },
        "videos": videos,
        "failures": failures,
    }


def write_manifest(manifest: dict[str, object], path: str | Path) -> Path:
    """Write the manifest as UTF-8 JSON and return the written path."""

    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with destination.open("w", encoding="utf-8") as handle:
        json.dump(manifest, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    return destination
