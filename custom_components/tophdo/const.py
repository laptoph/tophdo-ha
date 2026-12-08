"""Constants for the TOphDO integration."""

from datetime import timedelta
from zoneinfo import ZoneInfo

DOMAIN = "tophdo"

CONF_KEY = "key"
CONF_COOKIDOO = "cookidoo"

COOKIDOO_DOMAIN = "cookidoo"
MODE_OFF = "off"
MODE_CHECK = "check"
MODE_ON = "on"

# An item that disappears from Cookidoo must stay away this long (several polls)
# before its task is completed, so one wrong empty answer cannot clear the list.
MISSING_GRACE = timedelta(minutes=5)
RECIPE_RETRY = timedelta(hours=1)
RECIPE_TIMEOUT = timedelta(seconds=30)

UPDATE_INTERVAL = timedelta(seconds=60)
# Completed tasks stay visible in Home Assistant for this long.
DONE_VISIBLE = timedelta(days=7)
# TOphDO stores due times without a zone; app and server read them as Berlin time.
TIME_ZONE = ZoneInfo("Europe/Berlin")
