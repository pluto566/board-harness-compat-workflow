"""M3 replay compatibility for the unchanged order interpretation."""

from pathlib import Path

from ..snapshot import manifest_id, sha256

M3_ENGINE = "3bb8f736fd392f2e07f6c4524cf488a91242f5e335c9efe3135874c6f051353f"
REVIEWED_DIALOG = "8090244055c06f3955d20e4cc8d592ee0d02987b0b2626638fad2935db39215e"
M3_HASHES = {
    "__main__.py": "4d018557c50b339fb4e553137c48bde29b068c0cd0c7d3e1fb96456e9e87e7ff",
    "dialog.py": "80e70bb75f4dd0e3fb5b4877fd735233f61756d4841ed5471822e146dc7872cb",
    "providers.py": "aa79482dcfdf33c659c626fa53d5eb7bd305420cafa6641728d068df026608fa",
}


def compatible_m3_replay(engine):
    if engine != M3_ENGINE:
        return False
    # The reviewed dialog change only adds this version check. CLI parsing and
    # provider transport do not participate in deterministic revision replay.
    modules = Path(__file__).resolve().parents[1].glob("*.py")
    hashes = {path.name: sha256(path.read_bytes().replace(b"\r\n", b"\n")) for path in modules}
    return hashes.get("dialog.py") == REVIEWED_DIALOG and manifest_id({**hashes, **M3_HASHES}) == engine
