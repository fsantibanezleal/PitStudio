# SPDX-License-Identifier: Apache-2.0
"""Command line of the IL stages in the root environment: ``python -m pitstudio.robots.cli check-task --params FILE`` (FR-014-46).

The Isaac Lab lane runs Python 3.12 and cannot import the contract validators, so a job validates the task file here first: an invalid file
exits with code 2 before any GPU work and names the field; a valid one prints its configuration digest, which the training entry point records
in every checkpoint sidecar.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from pitstudio.robots.config import TaskParamsError, config_hash, validate_task_params


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="command", required=True)
    check = sub.add_parser("check-task", help="validate an IL task parameter file")
    check.add_argument("--params", type=Path, required=True)
    args = ap.parse_args(argv)
    try:
        params = json.loads(args.params.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(json.dumps({"ok": False, "error": f"{args.params.name} is not readable JSON: {exc}"}))
        return 2
    try:
        validate_task_params(params)
    except TaskParamsError as err:
        print(json.dumps({"ok": False, "error": str(err)}))
        return 2
    print(json.dumps({"ok": True, "config_sha256": config_hash(params), "task": params["task"]}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
