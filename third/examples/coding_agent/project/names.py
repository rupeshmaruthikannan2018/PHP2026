def initials(name):
    """First letters of all parts of a name, in capitals."""
    first, last = name.split(' ')
    return (first[0] + last[0]).upper()
