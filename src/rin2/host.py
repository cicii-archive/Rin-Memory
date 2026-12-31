"""Isolated Python entry, invoked by absolute path with -I."""
from pathlib import Path
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    if len(sys.argv) == 5 and sys.argv[1] == "consent":
        from rin2.roots import consent
        from rin2.service import profile
        home = Path(sys.argv[2]).resolve(strict=True)
        if profile(home).get("rin_roots") and not (home/"disabled").exists():
            try:
                consent(home, Path(sys.argv[3]), sys.argv[4])
            except TimeoutError:
                pass  # Another window is already asking for this root.
        sys.exit()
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
