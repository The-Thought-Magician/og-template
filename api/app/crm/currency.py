"""How a CRM shows a currency: the decimals of its amounts and its sign."""

DECIMALS = {"JPY": 0, "KWD": 3}
SIGNS = {"USD": "$", "EUR": "€", "GBP": "£", "INR": "₹"}


def shown(code: str) -> tuple[int, str]:
    """The decimals and the sign of a currency code. Any other code has two decimals and no sign."""
    return DECIMALS.get(code, 2), SIGNS.get(code, "")
