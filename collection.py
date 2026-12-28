"""Windows activity preferences and a shared date boundary."""
from datetime import date, timedelta
from release_info import VERSION

ALL = "all"
EXCLUDE = "exclude"
SELECTED = "selected"
MODES = (ALL, EXCLUDE, SELECTED)

TRIAL_PROFILE = "LifeTrace-1.6.1-Trial"


def capture_mode(store):
    previous = SELECTED if store.get("allowed", None) is not None else ALL
    mode = store.get("capture_mode", previous)
    return mode if mode in MODES else previous


def retention_start(today, days):
    """Zero retention days means keep indefinitely."""
    if days == 0:
        return date.min
    return today - timedelta(days=min(days - 1, today.toordinal() - 1))
