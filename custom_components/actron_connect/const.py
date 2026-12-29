"""Constants for the Actron Connect integration."""

from datetime import timedelta

DOMAIN = "actron_connect"

CONF_CONNECTION_MODE = "connection_mode"
CONF_LOCAL_HOST = "local_host"
CONF_ZONE_NAMES = "zone_names"
CONF_ZONE_COUNT = "zone_count"
CONF_BASE_URL = "base_url"
CONF_NINJA_HOST = "ninja_host"
CONF_EMAIL = "email"
CONF_PASSWORD = "password"
CONF_SCAN_INTERVAL = "scan_interval"
CONF_ADHOC_HOST = "adhoc_host"

MODE_LOCAL = "local"
MODE_CLOUD = "cloud"

DEFAULT_NAME = "Actron Connect"
DEFAULT_BASE_URL = "https://que.actronair.com.au/api/v0/bc"
DEFAULT_NINJA_HOST = "que.actronair.com.au"
DEFAULT_SCAN_INTERVAL = 20
DEFAULT_LOCAL_SCAN_INTERVAL = 10
DEFAULT_ADHOC_HOST = "192.168.1.115"
DEFAULT_ZONE_COUNT = 4

MIN_SCAN_INTERVAL = 5
MAX_SCAN_INTERVAL = 300
MAX_ZONES = 8
UPDATE_FAIL_BACKOFF = timedelta(seconds=15)
LOCAL_WRITE_SETTLE_SECONDS = 10.0
LOCAL_FOLLOWUP_REFRESH_SECONDS = 6.0

DID_IDENTITY = 1
DID_NETWORK = 2
DID_AIRCON_SETTINGS = 4
DID_ZONE_SETTINGS = 5
DID_AIRCON_STATE = 6
DID_TIMER = 7

HVAC_TO_MODE = {
    "auto": 0,
    "heat": 1,
    "cool": 2,
    "fan_only": 3,
}

MODE_TO_HVAC = {
    0: "auto",
    1: "heat",
    2: "cool",
    3: "fan_only",
}

FAN_TO_INT = {
    "low": 0,
    "medium": 1,
    "high": 2,
}

INT_TO_FAN = {
    0: "low",
    1: "medium",
    2: "high",
}

SERVICE_REFRESH = "refresh"
SERVICE_SET_TIMER = "set_timer"
SERVICE_CANCEL_TIMER = "cancel_timer"
SERVICE_RENAME_ZONE = "rename_zone"
SERVICE_SET_ZONE_COUNT = "set_zone_count"
SERVICE_RAW_EMIT = "raw_emit"
SERVICE_ADHOC_IDENTIFY = "adhoc_identify"
SERVICE_ADHOC_SCAN_WIFI = "adhoc_scan_wifi"
SERVICE_ADHOC_CONFIGURE_WIFI = "adhoc_configure_wifi"
