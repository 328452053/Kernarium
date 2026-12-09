#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-or-later
# The retained local entry uses the same seal and recovery authority.
set -euo pipefail
root=$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)
exec bash "$root/run-release.sh" "$@"
