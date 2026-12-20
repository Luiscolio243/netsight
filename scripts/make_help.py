"""Print the documented targets of a Makefile (``target: ## help``)."""

from __future__ import annotations

import re
import sys
from pathlib import Path

PATTERN = re.compile(r"^([a-zA-Z0-9_-]+):.*?## (.*)$")


def main() -> None:
    makefile = Path(sys.argv[1] if len(sys.argv) > 1 else "Makefile")
    for line in makefile.read_text(encoding="utf-8").splitlines():
        match = PATTERN.match(line)
        if match:
            print(f"  {match.group(1):<18} {match.group(2)}")


if __name__ == "__main__":
    main()
