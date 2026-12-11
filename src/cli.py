"""
CLI entry point for the geometry engine.

Usage:
    python -m src draw < drawing-payload.json
    python -m src draw_sheets < sheet-set-payload.json
    python -m src draw_shop < drawing-payload.json
    python -m src fixture_shapes FILE... --fixture LABEL=Name:mount

Reads JSON from stdin, outputs JSON to stdout:
    draw: { "payloadVersion": 1, "files": [...], "zip_base64": "..." }
"""

from __future__ import annotations

import argparse
import json
import sys

from pydantic import ValidationError


def main():
    if len(sys.argv) < 2:
        print(json.dumps({"error": "Usage: python -m src draw|draw_sheets|draw_shop|fixture_shapes"}), file=sys.stderr)
        sys.exit(1)

    command = sys.argv[1]

    if command == "fixture_shapes":
        from .dxf.fixture_shapes import fixture_shapes

        parser = argparse.ArgumentParser(prog="python -m src fixture_shapes")
        parser.add_argument("files", nargs="+")
        parser.add_argument("--fixture", action="append", default=[], metavar="LABEL=Name:mount")
        args = parser.parse_args(sys.argv[2:])
        try:
            json.dump(fixture_shapes(args.files, args.fixture), sys.stdout)
        except Exception as e:
            print(json.dumps({"error": str(e)}), file=sys.stderr)
            sys.exit(1)
    elif command in ("draw", "draw_sheets", "draw_shop"):
        from .drawing.bundle import draw, draw_sheets, draw_shop

        try:
            input_data = json.load(sys.stdin)
            handler = {"draw": draw, "draw_sheets": draw_sheets, "draw_shop": draw_shop}[command]
            json.dump(handler(input_data), sys.stdout)
        except ValidationError as e:
            print(json.dumps({
                "error": "Invalid drawing payload",
                "details": json.loads(e.json(include_url=False)),
            }), file=sys.stderr)
            sys.exit(2)
        except Exception as e:
            print(json.dumps({"error": str(e)}), file=sys.stderr)
            sys.exit(1)
    else:
        print(json.dumps({"error": f"Unknown command: {command}"}), file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
