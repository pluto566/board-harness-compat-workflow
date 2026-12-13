"""Assembly-wide redline finding codes that require exact L3 escalation."""

from __future__ import annotations

# Shared by L1 (single-end Murty probe) and L2 (block flow) so their escalation
# decisions never drift apart when one tier sees a bulk redline.
BULK_REDLINE_FINDING_CODES = frozenset(
    {
        "DIFF_PAIR_TWISTED_MISMATCH",
        "CURRENT_CAPACITY_EXCEEDED",
        "RETURN_CAPACITY_EXCEEDED",
        "WIRE_RATING_UNKNOWN",
        "POWER_SOURCE_CURRENT_INSUFFICIENT",
        "POWER_SOURCE_CONTENTION",
        "PUSH_PULL_CONTENTION",
        "OVERVOLTAGE_INJECTION",
        "UNWIRED_SIGNAL_PIN",
        "UNWIRED_POWER_RAIL",
        "MISSING_COMMON_GROUND",
    }
)


__all__ = ["BULK_REDLINE_FINDING_CODES"]
