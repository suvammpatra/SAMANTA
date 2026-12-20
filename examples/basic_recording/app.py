"""A tiny application that uses the third-party `packaging` library.

Record it with:   samanta record -- python app.py
"""

from packaging.specifiers import SpecifierSet
from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version, parse

SUPPORTED = SpecifierSet(">=1.0,<3")

for text in ["1.4.2", "2.0.0rc1", "3.1", "not-a-version"]:
    try:
        version = parse(text)
    except InvalidVersion as exc:
        print(f"{text!r}: invalid ({exc})")
        continue
    print(f"{text!r}: release={version.release} supported={SUPPORTED.contains(version, prereleases=True)}")

print(canonicalize_name("My_Cool.Package"))
print(Version("1.0") < Version("1.0.post1"))
