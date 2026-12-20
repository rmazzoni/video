import importlib.util
import sys
from pathlib import Path

sys.path.insert(0, r"D:\voice\venv\Lib\site-packages")
path = Path(r"D:\voice\scripts\frontend.py")
spec = importlib.util.spec_from_file_location("vox_frontend", path)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)

cases = (
    (2026, "duemila ventisei"),
    (1999, "mille novecento novantanove"),
    (1250, "mille duecento cinquanta"),
    (180, "centottanta"),
    (200500, "duecento mila cinquecento"),
)
failed = False
for value, expected in cases:
    got = module._it_int(value)
    ok = got == expected
    failed = failed or not ok
    print(("OK" if ok else "FAIL"), value, repr(got), "expected", repr(expected))

spoken = (
    ("2026", "duemila ventisei"),
    ("1999", "mille novecento novantanove"),
    ("1.250", "mille duecento cinquanta"),
    ("180", "centottanta"),
    ("200.500", "duecento mila cinquecento"),
)
for text, expected in spoken:
    got = module.normalize(text, "it", {})
    ok = got == expected
    failed = failed or not ok
    print(("OK" if ok else "FAIL"), text, repr(got), "expected", repr(expected))

if failed:
    raise SystemExit(1)
print("all checks passed")
