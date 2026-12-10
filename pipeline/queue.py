"""Queue helper used by the GitHub workflow.

  python -m pipeline.queue next [--state michigan]   -> prints the state to run (or nothing)
  python -m pipeline.queue mark --state michigan --status done|partial|failed [--note ...]
"""
from __future__ import annotations

import argparse
import os
from datetime import datetime, timezone

from .common import PROGRESS, read_json, settings, states_config, write_json


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["next", "mark"])
    ap.add_argument("--state", default="")
    ap.add_argument("--status", default="")
    ap.add_argument("--note", default="")
    a = ap.parse_args()
    prog = read_json(PROGRESS, {"version": settings()["version"], "states": {}})

    if a.cmd == "next":
        if a.state:
            nxt = a.state
        else:
            nxt = next((s["id"] for s in states_config()["queue"]
                        if prog["states"].get(s["id"], {}).get("status") != "done"), "")
        print(nxt)
        gh = os.environ.get("GITHUB_OUTPUT")
        if gh:
            with open(gh, "a") as f:
                f.write(f"state={nxt}\n")
        return

    st = prog["states"].setdefault(a.state, {})
    st["status"] = a.status
    st["updated_at"] = now()
    st.setdefault("started_at", now())
    if a.status == "done":
        st["finished_at"] = now()
    run = os.environ.get("GITHUB_RUN_ID")
    if run:
        st.setdefault("runs", []).append({
            "run": f"{os.environ.get('GITHUB_SERVER_URL')}/{os.environ.get('GITHUB_REPOSITORY')}/actions/runs/{run}",
            "status": a.status, "at": now(), "note": a.note})
    prog["version"] = settings()["version"]
    write_json(PROGRESS, prog)
    print(f"{a.state}: {a.status}")


if __name__ == "__main__":
    main()
