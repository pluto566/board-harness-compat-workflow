"""Read adapter inputs from the same bytes used for the workspace snapshot."""

from pathlib import Path

from ..io_utils import ReadOnceStore, require


def input_bytes(path: Path, store: ReadOnceStore | None, description: str) -> bytes:
    if store is not None:
        return store.get_bytes(path.relative_to(store.root).as_posix())
    require(path.is_file(), "MISSING_EVIDENCE", str(path), f"缺少 {description}")
    return path.read_bytes()
