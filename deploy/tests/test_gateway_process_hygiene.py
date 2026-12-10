"""Gateway healthcheck must not leak zombie processes (2026-12 ssl_client incident).

`wget ... | grep -q` let grep exit early, orphaning wget's ssl_client child; caddy as
PID 1 never reaped it, so ~17k zombies piled up. Guard both layers of the fix.
"""
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile
import unittest

DEPLOY = Path(__file__).resolve().parents[1]


def healthcheck_command():
    text = (DEPLOY / "public.Dockerfile").read_text(encoding="utf-8")
    joined = re.sub(r"\\\n\s*", " ", text)
    match = re.search(r"^HEALTHCHECK\b.*?\bCMD\s+(.+)$", joined, re.M)
    if not match:
        raise AssertionError("public.Dockerfile has no HEALTHCHECK CMD")
    return match.group(1).strip()


def gateway_block():
    text = (DEPLOY / "compose.public.yaml").read_text(encoding="utf-8")
    match = re.search(r"^  gateway:\n((?:    .*\n|\s*\n)+)", text, re.M)
    if not match:
        raise AssertionError("compose.public.yaml has no gateway service")
    return match.group(1)


class GatewayProcessHygieneTests(unittest.TestCase):
    def test_gateway_runs_with_init_as_pid1(self):
        self.assertRegex(gateway_block(), r"(?m)^    init: true$")

    def test_healthcheck_does_not_pipe_into_early_exit_reader(self):
        command = healthcheck_command()
        self.assertNotIn("|", command.replace("||", ""), "pipes can orphan wget's ssl_client")
        self.assertIn("wget", command)
        self.assertRegex(command, r"-T \d+", "wget needs its own timeout below HEALTHCHECK --timeout")

    def run_healthcheck(self, body, wget_status=0):
        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp) / "wget"
            fake.write_text(f"#!/bin/sh\nprintf '%s' '{body}'\nexit {wget_status}\n", encoding="utf-8")
            fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
            env = {"PATH": tmp + os.pathsep + "/usr/bin:/bin", "YOLO_PUBLIC_IP": "192.0.2.1"}
            return subprocess.run(["sh", "-c", healthcheck_command()], env=env, timeout=10).returncode

    def test_healthcheck_passes_only_when_database_connected(self):
        self.assertEqual(self.run_healthcheck('{"status":"ok","database":"connected"}'), 0)
        self.assertNotEqual(self.run_healthcheck('{"status":"ok","database":"disconnected"}'), 0)
        self.assertNotEqual(self.run_healthcheck(""), 0)
        self.assertNotEqual(self.run_healthcheck('{"database":"connected"}', wget_status=1), 0)


class GatewaySecurityHeaderTests(unittest.TestCase):
    def test_pages_cannot_be_framed_without_overriding_backend_policies(self):
        text = (DEPLOY / "Caddyfile.public").read_text(encoding="utf-8")
        self.assertRegex(text, r"(?m)^\s*header \?X-Frame-Options DENY$")
        self.assertRegex(text, r"(?m)^\s*header \?Content-Security-Policy \"frame-ancestors 'none'\"$")


if __name__ == "__main__":
    unittest.main()
