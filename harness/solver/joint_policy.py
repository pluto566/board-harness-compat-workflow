"""Shared policy for bounded Y-branch joint hazard evaluation."""

from __future__ import annotations

# Bounded product across Y-branch ends to avoid combinatorial explosion.
Y_JOINT_COMBO_LIMIT = 256

# Assembly-wide codes meaningful across branches; branch-local codes stay per-target.
Y_JOINT_GLOBAL_CODES = frozenset(
    {
        "CURRENT_CAPACITY_EXCEEDED",
        "RETURN_CAPACITY_EXCEEDED",
        "WIRE_RATING_UNKNOWN",
        "LOGIC_TOLERANCE_UNKNOWN",
        "POWER_SOURCE_CURRENT_INSUFFICIENT",
        "POWER_SOURCE_CONTENTION",
        "MISSING_COMMON_GROUND",
        "DIFF_PAIR_TWISTED_MISMATCH",
        "UNWIRED_POWER_RAIL",
        "LOGIC_LEVEL_MISMATCH",
        "OVERVOLTAGE_INJECTION",
    }
)
