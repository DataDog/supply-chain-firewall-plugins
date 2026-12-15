#!/usr/bin/env bash
# Unless explicitly stated otherwise all files in this repository are licensed
# under the Apache License 2.0.
# This product includes software developed at Datadog (https://www.datadoghq.com/).
# Copyright 2026-present Datadog, Inc.

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DIST_DIR="${REPO_ROOT}/dist"
PYTHON="${PYTHON:-python3}"

rm -rf "${DIST_DIR}"
mkdir -p "${DIST_DIR}"

cmp -s "${REPO_ROOT}/LICENSE" "${REPO_ROOT}/plugins/poetry/LICENSE" || { echo "ERROR: plugins/poetry/LICENSE differs from root LICENSE" >&2; exit 1; }
cmp -s "${REPO_ROOT}/NOTICE" "${REPO_ROOT}/plugins/poetry/NOTICE" || { echo "ERROR: plugins/poetry/NOTICE differs from root NOTICE" >&2; exit 1; }

rm -rf "${REPO_ROOT}/plugins/poetry/build" "${REPO_ROOT}"/plugins/poetry/*.egg-info
"${PYTHON}" -m build --wheel --outdir "${DIST_DIR}" "${REPO_ROOT}/plugins/poetry"

npm --prefix "${REPO_ROOT}/plugins/yarn" run build
cp "${REPO_ROOT}/plugins/yarn/dist/datadog_scfw_yarn_plugin.cjs" "${DIST_DIR}/datadog_scfw_yarn_plugin.cjs"

npm --prefix "${REPO_ROOT}/plugins/pnpm" run build
cp "${REPO_ROOT}/plugins/pnpm/dist/datadog_scfw_pnpm_plugin.cjs" "${DIST_DIR}/datadog_scfw_pnpm_plugin.cjs"

cp "${REPO_ROOT}/LICENSE" "${DIST_DIR}/LICENSE"
cp "${REPO_ROOT}/NOTICE" "${DIST_DIR}/NOTICE"

if command -v sha256sum >/dev/null 2>&1; then
  HASH_CMD=(sha256sum)
elif command -v shasum >/dev/null 2>&1; then
  HASH_CMD=(shasum -a 256)
else
  echo "error: neither sha256sum nor shasum is available" >&2
  exit 1
fi

(
  cd "${DIST_DIR}"
  artifacts=()
  while IFS= read -r item; do
    artifacts+=("${item}")
  done < <(for f in *; do [ -f "$f" ] && [ "$f" != "SHA256SUMS" ] && printf '%s\n' "$f"; done | LC_ALL=C sort)
  "${HASH_CMD[@]}" "${artifacts[@]}" > SHA256SUMS
  "${HASH_CMD[@]}" -c SHA256SUMS
)
