#!/usr/bin/env python3
"""Test generated-script cleanup without loading firmware or executing QEMU.

Run after bootstrap, or set A7IV_UPSTREAM to a local pinned a7iv-qemu checkout.
"""
import argparse
import ast
import contextlib
import copy
import io
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
UPSTREAM = Path(os.environ.get("A7IV_UPSTREAM", ROOT / "references/a7iv-qemu"))


def function(source, name, namespace):
    node = next(n for n in ast.parse(source).body if isinstance(n, ast.FunctionDef) and n.name == name)
    module = ast.Module(body=[ast.ImportFrom(module="__future__", names=[ast.alias(name="annotations")], level=0), node], type_ignores=[])
    exec(compile(ast.fix_missing_locations(module), name, "exec"), namespace)
    return namespace[name]


class SessionCleanupTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not (UPSTREAM / "tools/emu.py").is_file():
            raise unittest.SkipTest("Run tools/bootstrap.sh or set A7IV_UPSTREAM to a pinned checkout")
        (ROOT / ".tmp").mkdir(exist_ok=True)
        cls.workspace = tempfile.TemporaryDirectory(prefix="session-cleanup-", dir=ROOT / ".tmp")
        cls.addClassCleanup(cls.workspace.cleanup)
        cls.base = Path(cls.workspace.name)
        subprocess.run([ROOT / "tools/session-scripts.sh", UPSTREAM, cls.base], check=True,
                       capture_output=True, text=True)
        cls.emu = (cls.base / "1m2-emu.py").read_text()
        cls.cosim = (cls.base / "1m2-cosim.py").read_text()
        compile(cls.emu, "1m2-emu.py", "exec")
        compile(cls.cosim, "1m2-cosim.py", "exec")

    def start_namespace(self):
        run_dir = self.base / self.id().rsplit(".", 1)[-1]
        inputs = self.base / "firmware-free-inputs"
        inputs.mkdir(exist_ok=True)
        args = argparse.Namespace(name="test", inputs=str(inputs), sd1=None, sd2=None, cfx=None,
                                  ap_opts=None, cp_opts=None, fast=False, lockstep=2000000,
                                  restart=False, no_wait=False, boot_timeout=1, json=False,
                                  run_dir=str(run_dir), idle_timeout=1800, max_wall=3600,
                                  web_port=None, full_logs=False)
        proc = mock.Mock(pid=4321)
        proc.poll.return_value = None
        sess = {"name": "test", "pid": proc.pid, "fingerprint": "same", "run_dir": str(run_dir), "ready": False}
        namespace = dict(Path=Path, re=re, sys=sys, os=types.SimpleNamespace(fsencode=lambda p: b"socket"),
                         tempfile=tempfile, subprocess=mock.Mock(),
                         time=mock.Mock(), HERE=self.base, __file__=str(self.base / "1m2-emu.py"),
                         _session_file=mock.Mock(), VALID_NAME_RE=re.compile(r"^[a-z]+$"),
                         _inputs_fingerprint=mock.Mock(return_value="same"),
                         _read_session=mock.Mock(side_effect=[None, sess]),
                         _write_json_atomic=mock.Mock(), _now=mock.Mock(return_value=0),
                         _kill_session=mock.Mock(), _pid_alive=mock.Mock(return_value=True),
                         _wait_for_ready=mock.Mock(side_effect=SystemExit("readiness timeout")))
        namespace["subprocess"].Popen.return_value = proc
        start = function(self.emu, "cmd_start", namespace)
        self.addCleanup(lambda: namespace["subprocess"].Popen.call_args.kwargs["stdout"].close()
                        if namespace["subprocess"].Popen.called else None)
        return start, args, namespace, sess

    def test_existing_directory_is_preserved(self):
        start, args, ns, _ = self.start_namespace()
        path = Path(args.run_dir)
        path.mkdir()
        (path / "sentinel").touch()
        with self.assertRaisesRegex(SystemExit, "choose a new run directory"):
            start(args)
        self.assertTrue((path / "sentinel").is_file())
        ns["subprocess"].Popen.assert_not_called()

    def test_exited_supervisor_is_not_ready(self):
        alive = function(self.emu, "_pid_alive", dict(Path=Path))
        self.assertTrue(alive(os.getpid()))
        with subprocess.Popen([sys.executable, "-c", "pass"]) as child:
            os.waitid(os.P_PID, child.pid, os.WEXITED | os.WNOWAIT)
            self.assertFalse(alive(child.pid))
        self.assertFalse(alive(child.pid))

    def test_new_start_timeout_stops_owned_session(self):
        start, args, ns, _ = self.start_namespace()
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaisesRegex(SystemExit, "readiness timeout"):
            start(args)
        ns["_kill_session"].assert_called_once_with({"name": "test", "pid": 4321, "pgid": 4321})

    def test_interrupted_new_start_stops_owned_session(self):
        start, args, ns, _ = self.start_namespace()
        ns["_wait_for_ready"].side_effect = KeyboardInterrupt
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(KeyboardInterrupt):
            start(args)
        ns["_kill_session"].assert_called_once()

    def test_supervisor_registration_failure_stops_owned_session(self):
        start, args, ns, _ = self.start_namespace()
        ns["_read_session"].side_effect = None
        ns["_read_session"].return_value = None
        ns["subprocess"].Popen.return_value.poll.return_value = 1
        with self.assertRaisesRegex(SystemExit, "failed to start supervisor"):
            start(args)
        ns["_kill_session"].assert_called_once()

    def test_reused_session_timeout_preserves_session(self):
        start, args, ns, sess = self.start_namespace()
        ns["_read_session"].side_effect = None
        ns["_read_session"].return_value = sess
        ns["_touch_session"] = mock.Mock()
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaisesRegex(SystemExit, "readiness timeout"):
            start(args)
        ns["subprocess"].Popen.assert_not_called()
        ns["_kill_session"].assert_not_called()

    def test_no_wait_preserves_new_session(self):
        start, args, ns, _ = self.start_namespace()
        args.no_wait = True
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(start(args), 0)
        ns["_wait_for_ready"].assert_not_called()
        ns["_kill_session"].assert_not_called()

    def launch_fake_tree(self, path):
        # A shell wrapper, Python runner and TERM-resistant descendant model the
        # upstream runner hierarchy. Only these fixture process groups are killed.
        path.parent.mkdir(exist_ok=True)
        path.write_text("#!/bin/sh\n\"" + sys.executable + "\" -c 'import os,signal,subprocess,sys,time; "
                        "p=subprocess.Popen([sys.executable,\"-c\",\"import signal,time; signal.signal(signal.SIGTERM,signal.SIG_IGN); time.sleep(60)\"]); "
                        "open(sys.argv[1]+\".pids\",\"w\").write(str(os.getpid())+\" \"+str(p.pid)); time.sleep(60)' \"$0\" &\nwait\n")
        path.chmod(0o700)

    @staticmethod
    def running(pid):
        # A dead orphan may remain a zombie until this host's init reaps it.
        stat = Path(f"/proc/{pid}/stat")
        try:
            return stat.read_text().rsplit(")", 1)[1].split()[0] != "Z"
        except (FileNotFoundError, ProcessLookupError):
            return False

    def run_cosim_failure(self, partial=False, signum=None):
        fixture = self.base / self.id().rsplit(".", 1)[-1]
        fixture.mkdir()
        self.launch_fake_tree(fixture / "run.sh")
        if not partial:
            self.launch_fake_tree(fixture / "inputs/1m2-cp.sh")
        sock_dir = fixture / "sockets"
        sock_dir.mkdir()
        sentinel = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)
        self.addCleanup(lambda: (sentinel.terminate(), sentinel.wait()) if sentinel.poll() is None else None)
        children = []
        real_popen = subprocess.Popen

        def launch(*args, **kwargs):
            child = real_popen(*args, **kwargs)
            children.append(child)
            self.addCleanup(self.force_cleanup, child)
            pidfile = Path(args[0][0] + ".pids")
            deadline = time.monotonic() + 5
            while not pidfile.exists() and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertTrue(pidfile.exists(), "fixture runner did not start")
            return child

        fake_signal = types.SimpleNamespace(SIGTERM=signal.SIGTERM, SIGINT=signal.SIGINT,
                                            SIGKILL=signal.SIGKILL, SIG_IGN=signal.SIG_IGN,
                                            signal=mock.Mock())
        ns = dict(os=os, signal=fake_signal, subprocess=types.SimpleNamespace(Popen=launch, TimeoutExpired=subprocess.TimeoutExpired),
                  time=time, shutil=shutil, children=[], HERE=fixture, out=fixture, secs=1,
                  ap_env=dict(os.environ), cp_env=dict(os.environ), cp_extra="", sock_dir=sock_dir)
        function(self.cosim, "_cleanup", ns)
        function(self.cosim, "_stop", ns)
        # Execute the actual patched startup/finally with a controlled bridge failure.
        block = copy.deepcopy(next(n for n in ast.parse(self.cosim).body if isinstance(n, ast.Try)))
        failure = (ast.Expr(value=ast.Call(func=ast.Name(id="_stop", ctx=ast.Load()),
                                         args=[ast.Constant(int(signum)), ast.Constant(None)], keywords=[]))
                   if signum else ast.Raise(exc=ast.Call(func=ast.Name(id="RuntimeError", ctx=ast.Load()),
                                                        args=[ast.Constant("bridge failure")], keywords=[])))
        block.body = block.body[:2] + [failure]
        module = ast.fix_missing_locations(ast.Module(body=[block], type_ignores=[]))
        with self.assertRaises(FileNotFoundError if partial else SystemExit if signum else RuntimeError):
            exec(compile(module, "fake-cosim", "exec"), ns)
        for child in children:
            self.assertIsNotNone(child.returncode)
        descendants = [int(pid) for p in fixture.rglob("*.pids") for pid in p.read_text().split()]
        deadline = time.monotonic() + 2
        while any(self.running(pid) for pid in descendants) and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertTrue(descendants)
        self.assertFalse(any(self.running(pid) for pid in descendants))
        self.assertIsNone(sentinel.poll(), "cleanup affected an unrelated process")
        self.assertFalse(sock_dir.exists())
        self.assertEqual(len(children), 1 if partial else 2)

    @staticmethod
    def force_cleanup(child):
        if child.returncode is not None:
            return
        try:
            os.killpg(child.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        child.wait()

    def test_bridge_failure_cleans_descendants_only(self):
        self.run_cosim_failure()

    def test_partial_startup_cleans_first_tree(self):
        self.run_cosim_failure(partial=True)

    def test_termination_cleans_descendants_only(self):
        self.run_cosim_failure(signum=signal.SIGTERM)

    def test_signal_exit_status(self):
        stop = function(self.cosim, "_stop", {})
        for sig in (signal.SIGINT, signal.SIGTERM):
            with self.assertRaises(SystemExit) as caught:
                stop(sig, None)
            self.assertEqual(caught.exception.code, 128 + sig)


if __name__ == "__main__":
    unittest.main()
