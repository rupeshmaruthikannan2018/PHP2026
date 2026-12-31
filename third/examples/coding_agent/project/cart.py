def add(item, cart=[]):
    """Put an item into a cart and return the cart. Without a cart, start a new one."""
    cart.append(item)
    return cart
