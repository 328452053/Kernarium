# SPDX-License-Identifier: GPL-2.0-or-later
"""Offline regression checks for the live fixture harness."""

import io
import json
import os
import subprocess
import sys
import tempfile
from contextlib import redirect_stdout
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

kit = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(kit / "fixtures"))
live = import_module("live")


def login_and_clients(root):
    home = root / "home"
    home.mkdir()
    bin_dir = root / "bin"
    bin_dir.mkdir()
    executable = bin_dir / "systemd-run"
    executable.write_text(
        f"#!{sys.executable}\n"
        "import json,os,sys\n"
        "if sys.argv[1:]==['fail']:\n"
        " sys.stderr.write('old-prefix'+'x'*290+'final-tail'); sys.exit(19)\n"
        "print(json.dumps([os.getcwd(),os.environ.get('XDG_RUNTIME_DIR'),"
        "os.environ.get('DBUS_SESSION_BUS_ADDRESS'),os.umask(0),sys.stdin.read()]))\n"
    )
    executable.chmod(0o700)
    manager = bin_dir / "systemctl"
    manager.write_text(
        "#!/bin/sh\n"
        "printf '%s\\n' QT_ACCESSIBILITY=fixture GPG_AGENT_INFO=fixture SSH_AUTH_SOCK=fixture\n"
        "if [ -f ./polluted ]; then printf '%s\\n' Z_UNKNOWN=synthetic A_UNKNOWN=synthetic; fi\n"
    )
    manager.chmod(0o700)
    runtime = f"/run/user/{os.getuid()}"
    bus = f"unix:path={runtime}/bus"
    bindings = {key: str(root) for key in live.H.BIND}
    bindings["LOCAL_JOB_LOCK"] = str(root / "lock")
    sample = {
        "uid": os.getuid(),
        "cwd": str(home),
        "mask": 0o027,
        "env": {
            "PATH": str(bin_dir) + os.pathsep + os.environ["PATH"],
            "HOME": str(home),
            "DBUS_SESSION_BUS_ADDRESS": bus,
            "SSH_AUTH_SOCK": "not-part-of-the-fixture-login",
        },
    }
    account = SimpleNamespace(pw_dir=str(home))
    with patch.object(live.pwd, "getpwuid", return_value=account), live.login_context(sample, root):
        fixture = live.Live(root)
        transport = live.FixtureTransport(root, bindings, "f" * 64, fixture.failures)

        def expected(stdin):
            return [str(home), runtime, bus, 0o027, stdin]

        assert json.loads(transport.ssh(["systemd-run"], 10)) == expected("")
        assert json.loads(transport.ssh(["systemd-run"], 10, data=b"pipe")) == expected("pipe")
        with (root / "stream").open("w+b") as stream:
            stream.write(b"stream")
            stream.seek(0)
            assert json.loads(transport.ssh(["systemd-run"], 10, stream=stream)) == expected(
                "stream"
            )
        assert json.loads(fixture.R(["systemd-run"]).stdout) == expected("")
        proc = fixture.spawn(["systemd-run"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE)
        assert json.loads(proc.communicate(timeout=10)[0]) == expected("")
        try:
            transport.ssh(["systemd-run", "fail"], 10)
        except live.H.Refusal as failure:
            assert str(failure) == "command refused"
            assert failure.__notes__ == [f"systemd-run exit=19 stderr={'x' * 290 + 'final-tail'!r}"]
        else:
            raise AssertionError("failing command accepted")
        legacy = live.D.Transport(root, bindings, "f" * 64)
        assert json.loads(legacy.local(["systemd-run"], 10))[1:3] == [None, None]
        assert "SSH_AUTH_SOCK" not in transport.env
        argv = [
            sys.executable,
            "-I",
            "-B",
            str(kit / "requests/unit-kit/unit.py"),
            "manager-env",
            root,
            "a" * 32,
        ]
        assert transport.ssh(argv, 10) == b""
        (home / "polluted").touch()
        try:
            transport.ssh(argv, 10)
        except live.H.ManagerEnvironmentRefusal as failure:
            assert str(failure) == "manager environment refused: A_UNKNOWN Z_UNKNOWN"
        else:
            raise AssertionError("unknown manager names accepted")
    print(
        "PASS r4f login, cwd, umask, EOF/data/stream stdin, and fixture-only 300-byte stderr tail"
    )
    print("PASS r4g manager refusal relays names only through the driver")


def repeated_rows(root):
    class Row:
        def __init__(self, path):
            self.path = path
            self.failures = []

        def scenario(self, mutant):
            label = self.path.parent.name
            (self.path / "owned").write_text("fixture data")
            if label == "L5" and not mutant:
                self.failures.append("systemd-run exit=1 stderr='bus unavailable'")
                return False
            if label == "L6":
                return True
            if label == "L8":
                raise FileExistsError(17, "File exists", "stage")
            return not mutant

        def cleanup(self):
            if self.path.parent.name == "L7":
                raise RuntimeError("cleanup unknown")

    rows = [(f"L{i}", "scenario") for i in range(1, 26)]
    out = io.StringIO()
    with redirect_stdout(out):
        rc = live.run_rows(root, "fixture", rows, Row)
    assert rc == 1
    lines = out.getvalue().splitlines()
    assert any(
        line.startswith("L5 FAIL scenario: acceptance failed")
        and line.endswith("systemd-run exit=1 stderr='bus unavailable'")
        for line in lines
    )
    assert any(line.startswith("L6 FAIL scenario: negative control passed") for line in lines)
    assert any(line.startswith("L7 FAIL scenario: cleanup failed") for line in lines)
    assert any(
        line.startswith(
            "L8 FAIL scenario: [Errno 17] File exists: 'stage' at test-live-harness.py:"
        )
        for line in lines
    )
    assert lines[-2:] == ["L25 PASS", "R38 r4 LIVE INCOMPLETE 21/25: L5, L6, L7, L8"]
    assert {p.name for p in root.iterdir()} == {"L7"}
    good = root / "good"
    good.mkdir()
    with redirect_stdout(out):
        assert live.run_rows(good, "fixture", [("L1", "scenario")], Row) == 0
    assert out.getvalue().splitlines()[-1] == "R38 r4 LIVE COMPLETE 1/1"
    print(
        "PASS r4f failed rows continue, negative controls stay fatal to their row, and unsafe cleanup retains only its row"
    )
    print("PASS r4g non-command row failure includes the last traceback frame")


def unit_environments(root):
    fixture = live.Live(root)
    with patch.object(live.FixtureTransport, "install_H"):
        model = fixture.driver_fixture("unit-env")
    model.transport.login = {"env": {}, "limits": {}, "uid": os.getuid()}
    names = {"QT_ACCESSIBILITY", "GPG_AGENT_INFO", "SSH_AUTH_SOCK"}
    manager = {name: "fixture" for name in names}
    units = list(live.environment_units(model.host, model.transport))
    assert len(units) == 5
    for argv in units:
        first = argv.index("/usr/bin/env")
        (unset,) = [
            word.split("=", 2)[2]
            for word in argv[:first]
            if word.startswith("--property=UnsetEnvironment=")
        ]
        assert names <= set(unset.split())
        assert argv[first + 1] == "-i"
        probe = "import os,sys; print(sorted(set(sys.argv[1:]) & os.environ.keys()))"
        cmd = [sys.executable, "-I", "-B", "-c", probe, *sorted(names)]
        assignment_end = argv.index("/usr/bin/python3")
        result = subprocess.check_output(
            [*argv[first:assignment_end], *cmd], env=manager, timeout=10
        )
        assert result == b"[]\n"
    control = subprocess.check_output(cmd, env=manager, timeout=10)
    assert all(name.encode() in control for name in names)
    print(
        "PASS r4g five production unit descriptions unset manager extras and clear payload environment"
    )


def install_stage(root):
    fixture = live.Live(root)
    with patch.object(live.FixtureTransport, "install_H"):
        bootstrapped = fixture.driver_fixture("install")
    for host in (bootstrapped.host, fixture.fresh("install")):
        ident, _ = fixture.prep_install(host, "a" * 32, None)
        assert (host.run / "stage" / f"rel-{ident}" / "fixture").read_text() == "published fixture"
        try:
            fixture.prep_install(host, "b" * 32, None)
        except FileExistsError as error:
            assert error.filename == f"rel-{ident}"
        else:
            raise AssertionError("existing staged release accepted")
    print(
        "PASS r4g L17/L21 install fixture accepts bootstrapped parent and refuses an occupied release child"
    )


def token_cleanup(root):
    fixture = live.Live(root)
    token = "a" * 32
    name = live.H.unit_name("m-submit-probe1", token)
    stranger = live.H.unit_name("m-submit-probe1", "b" * 32)
    fixture.tokens.add(token)
    jobs = {"21": name, "22": stranger}
    units = {name: "activating", stranger: "active"}
    actions = []

    def manager(argv, _bound=30):
        operation, *arguments = argv[2:]
        output = ""
        if operation == "list-units":
            output = "".join(f"{unit} loaded {state} fixture\n" for unit, state in units.items())
        elif operation == "list-jobs":
            output = "".join(f"{job} {unit} start waiting\n" for job, unit in jobs.items())
        elif operation == "cancel":
            actions.append((operation, arguments))
            for job in arguments:
                jobs.pop(job)
        elif operation == "stop":
            actions.append((operation, arguments))
            for unit in arguments:
                units[unit] = "inactive"
        return SimpleNamespace(stdout=output, returncode=0)

    kernel = SimpleNamespace(cgroups=lambda: [], empty=lambda unit: units[unit] == "inactive")
    with (
        patch.object(fixture, "R", side_effect=manager),
        patch.object(live.H, "Host", return_value=kernel),
    ):
        fixture.cleanup()
    assert actions == [("cancel", ["21"]), ("stop", [name])]
    assert jobs == {"22": stranger} and units[stranger] == "active"
    print("PASS r4f row cleanup cancels its queued job and leaves foreign units and jobs alone")


if __name__ == "__main__":
    live.PREFLIGHT.check()
    with tempfile.TemporaryDirectory(dir=kit.parent, prefix="r4f-fixture-") as scratch:
        root = Path(scratch)
        commands = root / "commands"
        commands.mkdir()
        login_and_clients(commands)
        rows = root / "rows"
        rows.mkdir()
        repeated_rows(rows)
        token_cleanup(root)
        unit_environments(root)
        install_stage(root)
    with patch.object(os, "supports_dir_fd", set()):
        try:
            live.PREFLIGHT.check()
        except SystemExit as error:
            assert str(error).startswith("fixture preflight: Python needs os.mkfifo")
        else:
            raise AssertionError("missing Python feature accepted")
    print("PASS r4f missing dir_fd feature refuses in one line")
