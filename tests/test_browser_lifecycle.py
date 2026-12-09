from __future__ import annotations

import base64
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import threading
import time

import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_writer_restart_leaves_independent_browser_alive(tmp_path: Path) -> None:
    node = tmp_path / "node"
    node.write_text("#!/bin/sh\nexec sleep 60\n")
    node.chmod(0o700)
    browser = subprocess.Popen(["sleep", "60"])
    for name in ("Xvfb", "fluxbox", "x11vnc", "websockify", "chromium"):
        stub = tmp_path / name
        stub.write_text("#!/bin/sh\nexit 0\n")
        stub.chmod(0o700)
    env = {**os.environ, "PATH": f"{tmp_path}:/usr/bin:/bin", "BROWSER_PROFILE_DIR": str(tmp_path / "profile")}
    try:
        for _ in range(2):
            writer = subprocess.Popen(["sh", str(ROOT / "services/writer/entrypoint.sh")], env=env)
            try:
                time.sleep(0.1)
                assert writer.poll() is None
                # The writer must not launch or own any browser/display children.
                children = Path(f"/proc/{writer.pid}/task/{writer.pid}/children").read_text().strip()
                assert children == ""
            finally:
                writer.terminate()
                writer.wait(timeout=5)
            assert browser.poll() is None
        entrypoint = (ROOT / "services/writer/entrypoint.sh").read_text()
        assert "--watch" not in entrypoint
        assert "chromium" not in entrypoint.lower()
    finally:
        browser.terminate()
        browser.wait(timeout=5)


def _wait_for(predicate, timeout=5):
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        if predicate():
            return
        time.sleep(0.02)
    assert predicate(), "probe did not reach expected lifecycle state"


@pytest.fixture
def browser_probe(tmp_path):
    binary = tmp_path / "probe"
    binary.write_text("""#!/usr/bin/python3
import os, pathlib, signal, sys, time
name = pathlib.Path(sys.argv[0]).name
root = pathlib.Path(os.environ['PROBE_DIR'])
if name == 'xdpyinfo':
    sys.exit(0)
if name == 'node':
    (root / 'close-request').write_text('ok')
    os.kill(int(sys.argv[2]), signal.SIGTERM)
    sys.exit(0)
(root / (name + '.pid')).write_text(str(os.getpid()))
def stop(*args):
    if name == 'chromium':
        time.sleep(0.15)
        (root / 'chrome-clean-exit').write_text('ok')
    sys.exit(0)
signal.signal(signal.SIGTERM, stop)
while True: time.sleep(0.05)
""")
    binary.chmod(0o700)
    for name in ("Xvfb", "fluxbox", "x11vnc", "websockify", "chromium", "xdpyinfo", "node"):
        (tmp_path / name).symlink_to(binary)
    env = {**os.environ, "PATH": f"{tmp_path}:/usr/bin:/bin", "PROBE_DIR": str(tmp_path),
           "BROWSER_PROFILE_DIR": str(tmp_path / "profile")}
    return tmp_path, env


def test_browser_supervisor_reaps_children_and_excludes_duplicate_profile(browser_probe):
    root, env = browser_probe
    command = ["bash", str(ROOT / "services/writer/browser-entrypoint.sh")]
    first = subprocess.Popen(command, env=env, start_new_session=True)
    try:
        _wait_for(lambda: (root / "chromium.pid").exists())
        children = [int(p.read_text()) for p in root.glob("*.pid")]
        duplicate = subprocess.run(command, env=env, capture_output=True, timeout=3)
        assert duplicate.returncode != 0
        assert "profile" in duplicate.stderr.decode().lower()
        assert first.poll() is None
        assert (root / "profile").stat().st_mode & 0o777 == 0o700
        first.terminate()
        first.wait(timeout=5)
        assert (root / "close-request").read_text() == "ok"
        assert (root / "chrome-clean-exit").read_text() == "ok"
        assert all(not Path(f"/proc/{pid}").exists() for pid in children)
    finally:
        if first.poll() is None:
            os.killpg(first.pid, signal.SIGTERM)
            first.wait(timeout=5)


def test_existing_chromium_singleton_is_never_deleted(browser_probe):
    root, env = browser_probe
    profile = root / "profile"
    profile.mkdir()
    lock = profile / "SingletonLock"
    lock.symlink_to("example-host-12345")
    result = subprocess.run(["bash", str(ROOT / "services/writer/browser-entrypoint.sh")],
                            env=env, capture_output=True, timeout=3)
    assert result.returncode != 0
    assert "SingletonLock" in result.stderr.decode()
    assert lock.is_symlink()
    assert os.readlink(lock) == "example-host-12345"
    assert not (root / "chromium.pid").exists()


@pytest.mark.parametrize("same_pid", [False, True])
def test_clean_cdp_close_never_closes_a_different_browser(same_pid):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node 22 is required for the CDP shutdown probe")
    assert node is not None
    methods = []
    expected_pid = 123456

    class CDP(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def do_GET(self):
            if self.path == "/json/version":
                body = json.dumps({"webSocketDebuggerUrl": "ws://127.0.0.1:9222/devtools/browser/probe"}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            key = self.headers["Sec-WebSocket-Key"]
            accept = base64.b64encode(hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest())
            self.send_response(101)
            self.send_header("Upgrade", "websocket")
            self.send_header("Connection", "Upgrade")
            self.send_header("Sec-WebSocket-Accept", accept.decode())
            self.end_headers()
            self.connection.settimeout(3)
            for _ in range(2):
                header = self.rfile.read(2)
                if not header:
                    return
                length = header[1] & 127
                if length == 126:
                    length = int.from_bytes(self.rfile.read(2), "big")
                assert length < 65536
                mask = self.rfile.read(4)
                payload = self.rfile.read(length)
                message = json.loads(bytes(b ^ mask[i % 4] for i, b in enumerate(payload)))
                methods.append(message["method"])
                result = {"processInfo": [{"type": "browser", "id": expected_pid if same_pid else expected_pid + 1}]} if message["id"] == 1 else {}
                response = json.dumps({"id": message["id"], "result": result}).encode()
                self.wfile.write(bytes([0x81, len(response)]) + response)
                self.wfile.flush()

    server = None
    try:
        server = ThreadingHTTPServer(("127.0.0.1", 9222), CDP)
    except OSError:
        pytest.skip("CDP loopback port already occupied; never touch an existing browser")
    assert server is not None
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        script = (ROOT / "services/writer/browser-entrypoint.sh").read_text().split("<<'JS'\n", 1)[1].split("\nJS", 1)[0]
        result = subprocess.run([node, "-", str(expected_pid)], input=script, text=True, capture_output=True, timeout=7)
        assert result.returncode == (0 if same_pid else 1)
        assert methods == (["SystemInfo.getProcessInfo", "Browser.close"] if same_pid else ["SystemInfo.getProcessInfo"])
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)