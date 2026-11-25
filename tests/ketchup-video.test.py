#!/usr/bin/env python3
"""Exercise finite video matching and process cleanup with real subprocesses."""

import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path


DEFAULT_HELPER = Path(__file__).resolve().parents[1] / 'skills/ketchup-video/scripts/match-frames.py'
HELPER = Path(os.environ.get('KETCHUP_MATCH_HELPER', DEFAULT_HELPER))
FFMPEG = shutil.which('ffmpeg')


@unittest.skipUnless(FFMPEG and shutil.which('ffprobe') and os.name == 'posix', 'requires ffmpeg, ffprobe and POSIX')
class FrameMatchingTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='ketchup-video-test-')
        self.root = Path(self.temp.name)
        self.video = self.root / 'one second.mp4'
        self.slide = self.root / 'slide.png'
        base = [FFMPEG, '-v', 'error', '-f', 'lavfi', '-i', 'color=c=blue:s=64x64:r=24:d=1']
        subprocess.run(base + ['-c:v', 'libx264', '-threads', '1', str(self.video)], check=True, timeout=10)
        subprocess.run(base + ['-frames:v', '1', str(self.slide)], check=True, timeout=10)

    def tearDown(self):
        self.temp.cleanup()

    def command(self, timeout=5):
        return [sys.executable, str(HELPER), str(self.video), str(self.slide), '--timeout', str(timeout)]

    def test_matches_each_video_frame_once_and_exits(self):
        result = subprocess.run(self.command(), capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        frames = re.findall(r'^frame:(\d+)', result.stdout, re.MULTILINE)
        self.assertEqual([int(frame) for frame in frames], list(range(24)))
        self.assertEqual(result.stdout.count('lavfi.signalstats.YAVG=0'), 24)

    def test_rejects_a_missing_video_without_starting_a_match(self):
        self.video.unlink()
        result = subprocess.run(self.command(), capture_output=True, text=True, timeout=5)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('input file not found', result.stderr)
        self.assertEqual(result.stdout, '')

    def fake_matcher(self):
        bin_dir = self.root / 'bin'
        bin_dir.mkdir()
        pids = self.root / 'pids'
        script = bin_dir / 'ffmpeg'
        script.write_text(
            '#!' + sys.executable + '\n'
            'import os, signal, time\n'
            'signal.signal(signal.SIGTERM, signal.SIG_IGN)\n'
            'child = os.fork()\n'
            'if child:\n'
            '    with open(' + repr(str(pids)) + ', "w") as f: f.write(str(os.getpid()) + " " + str(child))\n'
            'while True: time.sleep(1)\n'
        )
        script.chmod(0o700)
        env = dict(os.environ, PATH=str(bin_dir) + os.pathsep + os.environ['PATH'])
        return env, pids

    def assert_stopped(self, pids):
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            result = subprocess.run(['ps', '-p', ','.join(map(str, pids)), '-o', 'stat='], capture_output=True, text=True)
            self.assertNotIn('Operation not permitted', result.stderr)
            states = result.stdout.split()
            if not states or all(state.startswith('Z') for state in states):
                return
            time.sleep(0.05)
        self.fail('processes survived cleanup: ' + repr(pids))

    def test_timeout_stops_matcher_and_its_child(self):
        env, pid_file = self.fake_matcher()
        pids = []
        try:
            result = subprocess.run(self.command(timeout=2), env=env, capture_output=True, text=True, timeout=8)
            pids = list(map(int, pid_file.read_text().split()))
            self.assertEqual(result.returncode, 124, result.stderr)
            self.assertIn('Discard partial scores', result.stderr)
            self.assert_stopped(pids)
        finally:
            if pid_file.exists():
                pids = list(map(int, pid_file.read_text().split()))
            for pid in pids:
                try: os.kill(pid, signal.SIGKILL)
                except ProcessLookupError: pass

    def test_cancellation_stops_matcher_and_its_child(self):
        env, pid_file = self.fake_matcher()
        wrapper = subprocess.Popen(self.command(timeout=10), env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        pids = []
        try:
            deadline = time.monotonic() + 5
            while not pid_file.exists() and time.monotonic() < deadline:
                time.sleep(0.02)
            pids = list(map(int, pid_file.read_text().split()))
            wrapper.terminate()
            _, stderr = wrapper.communicate(timeout=5)
            self.assertEqual(wrapper.returncode, 143, stderr)
            self.assertIn('cancelled', stderr)
            self.assert_stopped(pids)
        finally:
            if wrapper.poll() is None:
                wrapper.kill()
                wrapper.communicate()
            if pid_file.exists():
                pids = list(map(int, pid_file.read_text().split()))
            for pid in pids:
                try: os.kill(pid, signal.SIGKILL)
                except ProcessLookupError: pass


if __name__ == '__main__':
    unittest.main(verbosity=2)
