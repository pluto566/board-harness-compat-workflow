"""Voltage attribute validation helpers shared by role confirmation paths."""

from __future__ import annotations

from ..io_utils import ConfirmationRequiredV2


def check_voltage_tolerance(v_nom: int | None, v_tol: int | None, *, loc: str) -> None:
    """Same-sign rails compare magnitudes; a non-zero opposite-sign tolerance is invalid.

    A zero tolerance acts as an "unspecified" sentinel only for non-positive rails.
    """
    if v_nom is None or v_tol is None or (v_nom <= 0 and v_tol == 0):
        return
    if (v_nom < 0) != (v_tol < 0):
        raise ConfirmationRequiredV2("INVALID_ATTRIBUTE", loc, f"max_tolerant_mv ({v_tol}) 与 voltage_nom_mv ({v_nom}) 符号相反")
    if (v_tol < v_nom) if v_nom >= 0 else (v_tol > v_nom):
        raise ConfirmationRequiredV2("INVALID_ATTRIBUTE", loc, f"max_tolerant_mv ({v_tol}) 绝对值不能小于 voltage_nom_mv ({v_nom})")
