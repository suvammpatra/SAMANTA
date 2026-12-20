"""driftlib 1.0 - a stand-in third-party library."""


def slugify(text, separator="-"):
    return separator.join(text.lower().split())


def parse_ratio(text):
    numerator, denominator = text.split("/")
    return int(numerator) / int(denominator)


def chunk(items, size):
    return [items[i:i + size] for i in range(0, len(items), size)]
