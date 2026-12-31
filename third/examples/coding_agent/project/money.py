def parse(text):
    """An amount such as '$1,250.50' as a number."""
    return float(text.replace('$', ''))
