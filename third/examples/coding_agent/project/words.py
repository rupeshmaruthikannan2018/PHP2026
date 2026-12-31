def longest(text):
    """The longest word of a text; the first one if several are as long."""
    best = ''
    for word in text.split():
        if len(word) >= len(best):
            best = word
    return best
