#!/usr/bin/env bash
set -euo pipefail
python src/simulate.py
python src/verify.py
python src/report.py
pytest -q
