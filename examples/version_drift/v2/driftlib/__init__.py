"""driftlib 2.0 - same API, subtly different behaviour."""
import warnings


def slugify(text, separator="-"):
    # 2.0 strips punctuation (behaviour change)
    cleaned = "".join(ch for ch in text if ch.isalnum() or ch.isspace())
    return separator.join(cleaned.lower().split())


def parse_ratio(text):
    numerator, denominator = text.split("/")
    if int(denominator) == 0:
        raise ValueError("denominator must not be zero")  # 1.0 raised ZeroDivisionError
    return int(numerator) / int(denominator)


def chunk(items, size):
    warnings.warn("chunk() is deprecated; use itertools.batched", DeprecationWarning, stacklevel=2)
    return [items[i:i + size] for i in range(0, len(items), size)]
