"""Constants for the Mitsubishi IR remote custom integration."""

DOMAIN = "mitsubishi_remote"

# Config entry keys. CONF_TRANSMITTER is in `data`. The other keys are in
# `options`, so the options flow can change them.
CONF_TRANSMITTER = "transmitter"            # entity registry ID of the IR transmitter
CONF_RETRIES = "retries"                    # how many times to send a frame
CONF_REPEAT_GAP = "repeat_gap"              # seconds between the sends
CONF_INSTALL_POSITION = "install_position"  # slide switch in the remote (byte 14)

DEFAULT_NAME = "Mitsubishi AC"
DEFAULT_RETRIES = 1
DEFAULT_REPEAT_GAP = 0.35
DEFAULT_MIN_TEMP = 16
DEFAULT_MAX_TEMP = 31

# INSTALL_POS: where the indoor unit hangs on the wall (IR_PROTOCOL.md §3.10).
DEFAULT_INSTALL_POSITION = "center"
INSTALL_POSITIONS = ["left", "center", "right"]

# The only remote integration whose `raw:` command format the integration sends.
LOCALTUYA_RC = "localtuya_rc"

SERVICE_FORCE_SEND = "force_send"

# Independent on/off features, exposed as switch entities. All three are on by
# default.
FEATURE_DEFAULTS = {
    "isee": True,
    "clean": True,
    "plasma": True,
}
