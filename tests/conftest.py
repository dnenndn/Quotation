import os
import tempfile

# Set before the app is imported so tests never touch real data.
os.environ["IBB_DATA_DIR"] = tempfile.mkdtemp()
