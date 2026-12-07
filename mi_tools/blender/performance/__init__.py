"""Optional performance controls that preserve scene fidelity."""

from .settings import (
    MIPerformanceSettings,
    MIPerformance_PT_panel,
    get_performance_settings,
    register,
    unregister,
)

__all__ = (
    "MIPerformanceSettings",
    "MIPerformance_PT_panel",
    "get_performance_settings",
    "register",
    "unregister",
)
