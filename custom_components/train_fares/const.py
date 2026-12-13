"""Constants for the Train Fares integration."""

from datetime import timedelta
from typing import Final

DOMAIN: Final = "train_fares"

CONF_ORIGIN: Final = "origin"
CONF_ORIGIN_NAME: Final = "origin_name"
CONF_DESTINATION: Final = "destination"
CONF_DESTINATION_NAME: Final = "destination_name"
CONF_WEEKDAYS: Final = "weekdays"
CONF_WEEKS: Final = "weeks"
CONF_FAST_MINUTES: Final = "fast_minutes"

# Weekdays as Python numbers (Monday = 0) stored as strings for the selector.
WEEKDAYS: Final = ["0", "1", "2", "3", "4", "5", "6"]
DEFAULT_WEEKDAYS: Final = ["6"]
DEFAULT_WEEKS: Final = 8
MAX_WEEKS: Final = 12
DEFAULT_FAST_MINUTES: Final = 180

# Fares do not change by the minute: twice a day is enough and keeps the
# number of requests low (one search per day watched).
UPDATE_INTERVAL: Final = timedelta(hours=12)

EVENT_PRICE_DROP: Final = f"{DOMAIN}_price_drop"

STORAGE_VERSION: Final = 1

ATTRIBUTION: Final = "Datos de ouigo.com"
MANUFACTURER: Final = "OUIGO España"
WEBSITE: Final = "https://www.ouigo.com/es"
