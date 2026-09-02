"""Rel (RelationalAI) adapter — readiness check + campaign skeleton.

RelationalAI's engine is a managed cloud service; the `relationalai` Python
package + `rai` CLI (installed in this venv) need an authenticated account and
a database. Credentials must be provided by the user in the terminal (never
through the chat).

Setup (run yourself, once):
    .venv/bin/pip install relationalai          # already installed
    .venv/bin/rai init                          # create raiconfig.yaml
    .venv/bin/rai config set default.client_id     <your-id>
    .venv/bin/rai config set default.client_secret <your-secret>   # or use
    .venv/bin/rai connect                       # validate the connection
    .venv/bin/rai models scaffold --name rpt    # optional, create a model
or set env: RAI_CLIENT_ID, RAI_CLIENT_SECRET, RAI_DATABASE

After that, running this module prints connectivity status and (once a
database + model exist) can load graphs and run the concat oracle.

Usage:
    .venv/bin/python -m rpathtest.rel_tester check
"""
from __future__ import annotations

import argparse
import sys


def check() -> int:
    """Check whether the RelationalAI CLI/SDK is authenticated."""
    try:
        import relationalai  # noqa: F401
        print("relationalai SDK import: OK (version "
              f"{getattr(relationalai, '__version__', '?')})")
    except Exception as exc:  # noqa: BLE001
        print("relationalai SDK import FAILED:", exc)
        return 1
    import os
    from pathlib import Path
    creds = [k for k in ("RAI_CLIENT_ID", "RAI_CLIENT_SECRET", "RAI_DATABASE",
                         "RAI_REGION", "RAI_PROFILE")
             if os.environ.get(k)]
    cfg_files = [str(p) for p in (Path.cwd(), Path.home())
                 for p in [p / "raiconfig.yaml", p / ".relationalai"
                           / "config.toml"] if p.exists()]
    if creds or cfg_files:
        print("config hints found:", creds, cfg_files)
        print("AUTH CONFIG PRESENT. Run `.venv/bin/rai connect` to validate, "
              "then create/point at a database + model before campaigning.")
        return 0
    print("NOT AUTHENTICATED: no RAI_* env vars and no raiconfig.yaml found.")
    print("Run in your terminal (never share secrets in chat):")
    print("  .venv/bin/rai init")
    print("  .venv/bin/rai config set default.client_id <id>")
    print("  .venv/bin/rai config set default.client_secret <secret>")
    print("  .venv/bin/rai connect")
    return 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("mode", choices=["check", "campaign"], nargs="?",
                    default="check")
    args = ap.parse_args(argv)
    if args.mode == "check":
        return check()
    print("campaign not run yet: requires an authenticated RelationalAI "
          "database + model (see module docstring).")
    return check()


if __name__ == "__main__":
    sys.exit(main())
