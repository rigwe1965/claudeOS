"""The shipped seed script must only create neutral namespaces, never the owner's real clients."""
import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_seed_namespaces_are_neutral():
    spec = importlib.util.spec_from_file_location("seed_namespaces", ROOT / "scripts" / "seed_namespaces.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert [n.slug for n in mod.NAMESPACES] == ["global", "personal"]
