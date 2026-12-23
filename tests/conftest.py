import os
from pathlib import Path

# The engine reads its show folder on import; the tests run against tests/show.
os.environ["DRYSIGNAL_SHOW"] = str(Path(__file__).parent / "show")
