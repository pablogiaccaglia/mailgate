import sys
from pathlib import Path

# Lets the tests import the fake backend as `fake_mail`.
sys.path.insert(0, str(Path(__file__).parent))
