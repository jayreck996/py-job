#!/usr/bin/env python3
"""Read pipeline config from YML/PY-JOB/LINKEDIN/YML.yml and emit Actions outputs.

Usage:
    python3 .github/scripts/pipeline_config.py <step>

Steps: scrape | apply
"""

import os
import sys
from pathlib import Path

try:
    import yaml
except ImportError:
    import subprocess
    subprocess.check_call([sys.executable, "-m", "pip", "install", "pyyaml", "-q"])
    import yaml

STEPS = {"scrape", "apply"}
YML_PATH = Path("YML") / "PY-JOB" / "LINKEDIN" / "YML.yml"


def load_config() -> dict:
    if not YML_PATH.is_file():
        raise FileNotFoundError(
            f"YML config not found at {YML_PATH} — check out jayreck996/YML into YML/ "
            f"and ensure PY-JOB/LINKEDIN/YML.yml exists (see config/YML.yml template)."
        )
    with open(YML_PATH, encoding="utf-8") as f:
        data = yaml.safe_load(f)
    cfg = data.get("config")
    if not cfg:
        raise ValueError(f"{YML_PATH} has no 'config:' block")
    return cfg


def emit(outputs: dict) -> None:
    gha_output = os.environ.get("GITHUB_OUTPUT")
    if gha_output:
        with open(gha_output, "a", encoding="utf-8") as f:
            for k, v in outputs.items():
                if "\n" in str(v):
                    f.write(f"{k}<<_EOF_\n{v}\n_EOF_\n")
                else:
                    f.write(f"{k}={v}\n")
    else:
        for k, v in outputs.items():
            print(f"{k}={v}")


def required(cfg: dict, *keys: str):
    node = cfg
    for k in keys:
        node = node.get(k) if isinstance(node, dict) else None
    if node in (None, ""):
        raise ValueError(f"config.{'.'.join(keys)} is required but not set in YML.yml")
    return node


def main():
    if len(sys.argv) < 2 or sys.argv[1] not in STEPS:
        print(f"Usage: pipeline_config.py <{'|'.join(sorted(STEPS))}>", file=sys.stderr)
        sys.exit(1)

    cfg = load_config()

    xls_repo     = required(cfg, "repositories", "xls")
    xls_checkout = cfg.get("repositories", {}).get("xls_checkout", "XLS")
    pdf_repo     = required(cfg, "repositories", "pdf")
    pdf_checkout = cfg.get("repositories", {}).get("pdf_checkout", "PDF")
    log_repo     = required(cfg, "repositories", "log")
    log_checkout = cfg.get("repositories", {}).get("log_checkout", "LOG")
    jobs_csv     = required(cfg, "paths", "jobs_csv")
    resume_pdf   = required(cfg, "paths", "resume_pdf")
    xls_path     = required(cfg, "paths", "xls_path")
    log_file     = required(cfg, "paths", "log_file")

    secrets = cfg.get("secrets", {})
    scrape_secret  = secrets.get("scrape_url",    "PY_JOB_SCRAPE_URL")
    apply_secret   = secrets.get("apply_url",     "PY_JOB_APPLY_URL")
    shared_secret  = secrets.get("shared_secret", "PY_JOB_SHARED_SECRET")
    phone_secret   = secrets.get("phone",         "PY_JOB_PHONE")
    log_pat        = secrets.get("log_pat",        "LOG_PAT")

    read_cfg  = cfg.get("steps", {}).get("read", {})
    write_cfg = cfg.get("steps", {}).get("write", {})
    search    = read_cfg.get("search", {})

    emit({
        "xls_repository":    xls_repo,
        "xls_checkout_path": xls_checkout,
        "pdf_repository":    pdf_repo,
        "pdf_checkout_path": pdf_checkout,
        "log_repository":    log_repo,
        "log_checkout_path": log_checkout,
        "jobs_csv":          jobs_csv,
        "resume_pdf":        resume_pdf,
        "xls_path":          xls_path,
        "log_file":          log_file,
        "scrape_url_secret": scrape_secret,
        "apply_url_secret":  apply_secret,
        "shared_secret_name": shared_secret,
        "phone_secret_name": phone_secret,
        "log_pat_name":      log_pat,
        "search_keywords":   search.get("keywords", "service desk"),
        "search_location":   search.get("location", ""),
        "search_max":        str(search.get("max_results", 50)),
        "apply_cap":         str(write_cfg.get("apply_cap_per_run", 10)),
    })


if __name__ == "__main__":
    sys.exit(main())
