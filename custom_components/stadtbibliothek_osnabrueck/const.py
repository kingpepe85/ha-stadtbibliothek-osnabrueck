"""Constants."""

from datetime import timedelta

DOMAIN = "stadtbibliothek_osnabrueck"

CONF_CARD_NUMBER = "card_number"
CONF_LEAD_DAYS = "lead_days"

DEFAULT_LEAD_DAYS = 3
UPDATE_INTERVAL = timedelta(hours=4)

SERVICE_RENEW_DUE = "renew_due"
ATTR_CONFIG_ENTRY_ID = "config_entry_id"

EVENT_RENEWED = f"{DOMAIN}_renewed"
