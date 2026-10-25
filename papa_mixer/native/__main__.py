"""python3 -m papa_mixer.native: build the effects' plugins (install.sh does)."""

import sys

from . import build

problems = build()
for problem in problems:
    print(f"  Not built: {problem}", file=sys.stderr)
print("Effects: " + ("built" if not problems else "some are not available (see above)"))
