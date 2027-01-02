"""Entry point for hosts that look for an app in the project root, such as Vercel."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent / "src"))

from hubspot_lead_demo.server import create  # noqa: E402 - needs the path above

app = create()
