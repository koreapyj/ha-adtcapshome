from __future__ import annotations

from typing import Final

DOMAIN: Final = "adtcapshome"
MANUFACTURER: Final = "SK shieldus"

BASE_URL: Final = "https://adtcapshome.co.kr:8443"
CHANNEL: Final = "ADT_HOME_APP_SERVICE"
APPSYNC_HOST: Final = "aa2dwt2kxbfl5dd7nwss5aosaa.appsync-api.ap-northeast-2.amazonaws.com"

CONF_USER_ID: Final = "user_id"

CONF_SCAN_INTERVAL: Final = "scan_interval"
CONF_ARCHIVE_ENABLED: Final = "archive_enabled"
CONF_ARCHIVE_MEDIA_DIR: Final = "archive_media_dir"
CONF_ARCHIVE_SUBPATH: Final = "archive_subpath"
CONF_ARCHIVE_TEMPLATE: Final = "archive_template"
CONF_ARCHIVE_RETENTION_DAYS: Final = "archive_retention_days"

DEFAULT_SCAN_INTERVAL: Final = 60
MIN_SCAN_INTERVAL: Final = 10
MAX_SCAN_INTERVAL: Final = 3600
DEFAULT_ARCHIVE_TEMPLATE: Final = (
    "{device_type}/{device_id}/{time:%Y/%m/%d}/{device_id}_{time:%Y-%m-%d_%H-%M-%S}.mp4"
)
DEFAULT_ARCHIVE_RETENTION_DAYS: Final = 0

PARTITION_ARMED: Final = "SECURITY_ON"
PARTITION_DISARMED: Final = "SECURITY_OFF"
SENSOR_OPEN_PREFIX: Final = "SENSOR_OPEN"
DEVICE_CONNECTED: Final = "DEVICE_CONNECT"
DEVICE_TYPE_DOORCAM: Final = "DOORCAM"

REQUEST_ARM: Final = "1"
REQUEST_DISARM: Final = "0"

STATUS_SAVE_COMPLETE: Final = "SAVE_COMPLETE"
STATUS_COMMAND_FAILED: Final = frozenset(
    {"SECURITY_ON_FAIL", "SECURITY_OFF_FAIL", "TIMEOUT", "FAILED"}
)
STATUS_REFRESH: Final = frozenset(
    {
        "SECURITY_ON",
        "SECURITY_ON_WINDOW",
        "SECURITY_ON_CHECK",
        "SECURITY_OFF",
        "USER_DEFINE_SCHEDULE",
        "SENSOR_OPEN_SNOOZE",
        "SENSOR_OPEN",
        "SENSOR_OPEN_IN_SECURITY",
        "SENSOR_CLOSE",
        "SENSOR_OPEN_LONG",
        "DEVICE_CONNECT",
        "DEVICE_DISCONNECT",
        "RELOAD",
    }
    | STATUS_COMMAND_FAILED
)
DOORCAM_EVENT_TYPES: Final = {
    "DOORVIEW_INVADER": "motion",
    "DOORVIEW_RECORD": "record",
    "DOORVIEW_PROWL": "prowl",
}
EVENT_RECORDING_SAVED: Final = "recording_saved"

RECENT_RECORDINGS: Final = 20
ALL_RECORDINGS: Final = 1000
