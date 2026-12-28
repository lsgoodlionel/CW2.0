#!/usr/bin/env python3
"""Capture or verify a native rollback point without switching a release."""
import argparse
import json
from pathlib import Path
import signal
import sys

from upgrade_ops.core import Halt
from upgrade_ops.native_point import capture, verify_points


def interrupted(_signal, _frame):
    raise Halt('native_capture_interrupted')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--app-dir', required=True, type=Path)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--capture', metavar='JOB')
    mode.add_argument('--verify', metavar='JOB')
    parser.add_argument('--source-commit')
    parser.add_argument('--quarantine', action='append', default=[])
    args = parser.parse_args()
    if sys.version_info < (3, 12):
        raise Halt('python_3_12_or_newer_required')
    root = args.app_dir.absolute()
    if args.capture:
        signal.signal(signal.SIGTERM, interrupted)
        signal.signal(signal.SIGHUP, interrupted)
        print(json.dumps({'registered': str(capture(root, args.capture, args.source_commit or ''))}))
    else:
        print(json.dumps({'verified': verify_points(root, args.verify, set(args.quarantine))}))


if __name__ == '__main__':
    try:
        main()
    except Halt as exc:
        print(json.dumps({'status': 'stopped', 'reason': str(exc)}), file=sys.stderr)
        sys.exit(1)
    except Exception:
        print('{"status":"stopped","reason":"unexpected_error_output_suppressed"}', file=sys.stderr)
        sys.exit(1)
