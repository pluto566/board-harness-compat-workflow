"""Lightweight output-directory write-protection guards and board-spec parser."""

from __future__ import annotations

from pathlib import Path

from ..io_utils import ConfirmationRequiredV2

REPO_ROOT = Path(__file__).resolve().parents[2]
PROTECTED_DIR_NAMES: tuple[str, ...] = (
    "fixtures",
    "exports",
    "pintable",
    "eval",
    "cases",
    "evidence",
    "harness",
    "tools",
    "tests",
    "docs",
    ".git",
    ".github",
)


def parse_board_spec(spec: str) -> tuple[str, Path, str | None]:
    """Parse `<board_id>=<path>[:pcb_name]`, preserving Windows drive colons like `D:\\...`."""
    if "=" not in spec:
        raise ValueError(f"板卡参数格式错误，需要 <board_id>=<path>[:pcb_name]: {spec!r}")
    board_id, rest = (part.strip() for part in spec.split("=", 1))
    if not board_id or any(ch in board_id for ch in ("/", "\\", ":")):
        raise ValueError(f"无效 board_id: {board_id!r}")
    if not rest:
        raise ValueError(f"板卡 {board_id!r} 缺少数据源路径")

    pcb_name: str | None = None
    colon_idx = rest.rfind(":")
    # On Windows, index 1 after a single ASCII letter (`D:\...`, `C:rel`) is a drive colon.
    if colon_idx >= 2:
        cand_path, cand_pcb = rest[:colon_idx].strip(), rest[colon_idx + 1 :].strip()
        if not cand_pcb or "/" in cand_pcb or "\\" in cand_pcb:
            raise ValueError(f"板卡 {board_id!r} 的 :pcb_name 为空或非法: {cand_pcb!r}")
        rest, pcb_name = cand_path, cand_pcb
    elif colon_idx == 0 or (colon_idx == 1 and not rest[0].isalpha()):
        raise ValueError(f"无效板卡路径规格: {spec!r}")
    return board_id, Path(rest), pcb_name


def validate_safe_output_dir(out_dir: Path | str) -> Path:
    raw_str = str(out_dir).strip()
    if not raw_str:
        raise ConfirmationRequiredV2("INVALID_OUT_DIR", "out_dir", "out_dir 不能为空")
    raw = Path(raw_str).expanduser()
    candidates = [raw.resolve()] + ([] if raw.is_absolute() else [(REPO_ROOT / raw).resolve()])
    repo_resolved = REPO_ROOT.resolve()
    for target in candidates:
        if target == repo_resolved:
            raise ConfirmationRequiredV2("PROTECTED_OUTPUT_DIR", raw_str, f"写保护拦截：禁止将输出直接写入仓库根目录 ({raw_str})")
        for name in PROTECTED_DIR_NAMES:
            protected = (REPO_ROOT / name).resolve()
            if target == protected or target.is_relative_to(protected):
                exc = ConfirmationRequiredV2(
                    "PROTECTED_OUTPUT_DIR",
                    raw_str,
                    f"写保护拦截：禁止将输出写入受保护/冻结目录 {name}/ ({raw_str})",
                )
                exc.protected_dir = name  # type: ignore[attr-defined]
                raise exc
    primary = candidates[0]
    if primary.exists() and not primary.is_dir():
        raise ConfirmationRequiredV2("INVALID_OUT_DIR", raw_str, f"out_dir 已存在且不是目录: {raw_str}")
    return primary
