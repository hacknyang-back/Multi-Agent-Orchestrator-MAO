#!/usr/bin/env bash
# 프로젝트 전용 환경 구성: sudo·전역 설치 없이 uv와 Python 3.12를 .tools/ 아래에만 둔다.
set -euo pipefail
cd "$(dirname "$0")"
[ -x .tools/bootstrap/bin/uv ] || { python3 -m venv .tools/bootstrap && .tools/bootstrap/bin/pip install -q uv==0.14.0; }
export UV_PYTHON_INSTALL_DIR="$PWD/.tools/python"
.tools/bootstrap/bin/uv sync --python 3.12 "$@"
