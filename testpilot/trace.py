"""Append-only JSONL trace of every thought and tool call, for debugging and auditing agent runs."""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Any


class Tracer:
    def __init__(self, path: str | Path | None, echo: bool = False) -> None:
        self.path = Path(path) if path else None
        self.echo = echo
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text("")

    def log(self, event: str, **data: Any) -> None:
        record = {"ts": round(time.time(), 3), "event": event, **data}
        if self.path:
            with self.path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(record, default=str) + "\n")
        if self.echo:
            if event == "tool":
                flag = " (error)" if data.get("is_error") else ""
                print(f"  [turn {data['turn']:>2}] -> {data['name']}{flag}", file=sys.stderr)
            elif event == "thought":
                first = data["text"].strip().splitlines()[0][:110]
                print(f"  [turn {data['turn']:>2}] {first}", file=sys.stderr)
