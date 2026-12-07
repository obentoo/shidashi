"""Where the checkout under test is, and the PATH a systemd unit starts with.

Shared by the tests that read the repository's own files (README, workflows, ``lab/``).
"""

from pathlib import Path

import shidashi

CHECKOUT = Path(shidashi.__file__).resolve().parents[1]
#: systemd's default PATH for a unit: what a timer-started script finds, not the shell's.
STANDARD_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
