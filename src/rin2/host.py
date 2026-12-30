"""Isolated Python entry, invoked by absolute path with -I."""
from pathlib import Path
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    if len(sys.argv) != 3:
        raise SystemExit("expected mode and private profile directory")
    mode, home = sys.argv[1], Path(sys.argv[2]).resolve(strict=True)
    if mode == "serve":
        from rin2.service import serve
        serve(home)
    elif mode in ("hook", "mcp"):
        from rin2.adapter import run
        run(home, mode)
    else:
        raise SystemExit("unsupported mode")
