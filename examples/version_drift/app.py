"""Application code that depends on driftlib."""
import driftlib

print(driftlib.slugify("Hello World"))
print(driftlib.slugify("Hello, World!"))
print(driftlib.parse_ratio("3/4"))
try:
    driftlib.parse_ratio("1/0")
except Exception as exc:
    print("error:", type(exc).__name__)
print(driftlib.chunk([1, 2, 3, 4, 5], 2))
