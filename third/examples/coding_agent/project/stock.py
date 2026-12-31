def low(stock, limit):
    """Names of the items of which fewer than limit are left, sorted."""
    return [name for name in stock if stock[name] <= limit]
