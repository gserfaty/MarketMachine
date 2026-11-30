import time
from pathlib import Path

# When this package was imported and how many source files it had; app.py compares these with the files
# on disk to spot a redeploy that left old modules loaded.
LOADED_NS = time.time_ns()
N_FILES = len(list(Path(__file__).parent.rglob("*.py")))
