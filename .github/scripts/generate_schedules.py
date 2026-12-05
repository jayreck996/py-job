"""Build dashboard schedule details from GitHub Actions workflow configuration."""
import json
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]


def generate():
    schedules = []
    for path in sorted((ROOT / ".github/workflows").glob("*.y*ml")):
        workflow = yaml.load(path.read_text(), Loader=yaml.BaseLoader)
        for entry in workflow.get("on", {}).get("schedule", []):
            schedules.append({
                "workflow": workflow.get("name", path.stem),
                "file": path.name,
                "cron": entry["cron"],
                "timezone": entry.get("timezone", "UTC"),
            })
    output = ROOT / "docs/schedules.json"
    output.write_text(json.dumps({"schedules": schedules}, indent=2) + "\n")
    print(f"Written {len(schedules)} schedules to {output}")


if __name__ == "__main__":
    generate()
