"""Constants."""

from datetime import timedelta

DOMAIN = "stadtbibliothek_osnabrueck"

CONF_CARD_NUMBER = "card_number"
CONF_LEAD_DAYS = "lead_days"

DEFAULT_LEAD_DAYS = 3
# The loans only change when someone renews, borrows or returns, so twice a
# day is enough and keeps logins at the portal rare.
UPDATE_INTERVAL = timedelta(hours=12)

SERVICE_RENEW_DUE = "renew_due"
ATTR_CONFIG_ENTRY_ID = "config_entry_id"

EVENT_RENEWED = f"{DOMAIN}_renewed"
