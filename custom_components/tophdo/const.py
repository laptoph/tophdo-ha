"""Constants for the TOPhDo integration."""

from datetime import timedelta
from zoneinfo import ZoneInfo

DOMAIN = "tophdo"

CONF_KEY = "key"

UPDATE_INTERVAL = timedelta(seconds=60)
# Completed tasks stay visible in Home Assistant for this long.
DONE_VISIBLE = timedelta(days=7)
# TOPhDo stores due times without a zone; app and server read them as Berlin time.
TIME_ZONE = ZoneInfo("Europe/Berlin")
