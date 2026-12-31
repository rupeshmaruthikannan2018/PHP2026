def add_minutes(hour, minute, more):
    """The time (hour, minute) after more minutes, on a 24 hour clock."""
    minute += more
    return hour + minute // 60, minute % 60
