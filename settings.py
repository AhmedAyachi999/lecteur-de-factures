"""Things you may want to change."""

MODEL = "qwen3-vl:8b-instruct"

# Used when an invoice shows no currency.
CURRENCY = "TND"

# Your own tax numbers (digits are enough). The model sometimes takes the
# client's number for the supplier's; these are never accepted as a supplier.
OWN_TAX_IDS = ["736439"]
