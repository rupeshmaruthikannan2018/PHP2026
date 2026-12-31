def domain(address):
    """The part of an email address after the @, in small letters."""
    return address.split('@')[0]
