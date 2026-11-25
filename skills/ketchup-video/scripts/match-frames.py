#!/usr/bin/env python3
"""Print frame timestamps and luma differences against a slide, then exit."""

import argparse
import math
import os
import signal
import subprocess
import sys
import time
from pathlib import Path


class Cancelled(Exception):
    def __init__(self, signum):
        self.signum = signum


def cancel(signum, _frame):
    raise Cancelled(signum)


def stop_group(process):
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        process.wait()
        return
    try:
        process.wait(timeout=1)
    except subprocess.TimeoutExpired:
        pass
    finally:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait()


def run(command, deadline, capture=False):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise subprocess.TimeoutExpired(command, 0)
    process = subprocess.Popen(
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE if capture else None,
        text=True,
        start_new_session=True,
    )
    try:
        output, _ = process.communicate(timeout=remaining)
        if process.returncode:
            raise subprocess.CalledProcessError(process.returncode, command)
        return output
    finally:
        previous = {sig: signal.signal(sig, signal.SIG_IGN) for sig in (signal.SIGINT, signal.SIGTERM)}
        try:
            stop_group(process)
        finally:
            for sig, handler in previous.items():
                signal.signal(sig, handler)


def positive_seconds(value):
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        raise argparse.ArgumentTypeError('expected a finite number greater than zero')
    return number


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('video', type=Path)
    parser.add_argument('slide', type=Path)
    parser.add_argument('--timeout', type=positive_seconds, default=60,
                        help='wall-clock limit for probing and matching together, in seconds (default: 60)')
    args = parser.parse_args()
    if os.name != 'posix':
        parser.error('this helper requires macOS or Linux process groups')
    for path in (args.video, args.slide):
        if not path.is_file():
            parser.error('input file not found: ' + str(path))
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, cancel)
    deadline = time.monotonic() + args.timeout
    try:
        duration = run([
            'ffprobe', '-v', 'error', '-select_streams', 'v:0',
            '-show_entries', 'stream=duration', '-of', 'csv=p=0',
            str(args.video.resolve()),
        ], deadline, capture=True).strip()
        try:
            positive_seconds(duration)
        except (ValueError, argparse.ArgumentTypeError):
            raise ValueError('video must have a known, finite duration') from None
        run([
            'ffmpeg', '-hide_banner', '-loglevel', 'error', '-nostdin',
            '-i', str(args.video.resolve()),
            '-loop', '1', '-i', str(args.slide.resolve()),
            '-filter_complex',
            '[0:v:0][1:v:0]blend=all_mode=difference:shortest=1,'
            'signalstats,metadata=mode=print:key=lavfi.signalstats.YAVG:file=-:direct=1',
            '-t', duration, '-an', '-f', 'null', '-',
        ], deadline)
        return 0
    except subprocess.TimeoutExpired:
        print('Frame matching timed out; its process group was stopped. Discard partial scores.', file=sys.stderr)
        return 124
    except Cancelled as exc:
        print('Frame matching cancelled; its process group was stopped. Discard partial scores.', file=sys.stderr)
        return 128 + exc.signum
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        print('Frame matching failed: ' + str(exc), file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
