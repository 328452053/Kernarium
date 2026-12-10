# SPDX-License-Identifier: GPL-2.0-or-later
"""Start an Android test guest with the row as the launcher process's parent."""

import importlib.util
import os
import subprocess
from pathlib import Path

REPOSITORY = Path(__file__).resolve().parents[3]
# Reuse the Android launcher's instance and command builders as the other Android runners do.
SPEC = importlib.util.spec_from_file_location("boot_android", REPOSITORY / "tools/boot_android.py")
assert SPEC is not None and SPEC.loader is not None
boot_android = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(boot_android)


def launch(
    arguments: list[str], log: Path
) -> tuple[subprocess.Popen, boot_android.android_instance.Release]:
    options = boot_android.parse_arguments(arguments)
    release = boot_android.release_path(options.release)
    identity = boot_android.android_instance.read_release(release)
    decision = boot_android.plan_start(options, identity, options.instance)
    emulator = boot_android.resolve_executable(options.emulator)
    boot_android.android_instance.apply(options.instance, identity, decision)
    command = boot_android.emulator_command(
        options,
        release,
        options.instance / boot_android.android_instance.DATA_DISK,
        emulator,
        boot_android.data_capacity(options, identity),
    )
    boot_android.ensure_loopback_port_available(options.adb_port)
    adb = boot_android.resolve_executable(options.adb, sdk_fallback=True)
    boot_android.disconnect_adb(adb, f"127.0.0.1:{options.adb_port}")
    with log.open("ab") as stream:
        process = subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=stream,
            stderr=subprocess.STDOUT,
            start_new_session=True,
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        )
    return process, identity
