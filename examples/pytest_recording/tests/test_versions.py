from packaging.specifiers import SpecifierSet
from packaging.version import Version, parse


def test_ordering():
    assert parse("1.10") > parse("1.9")


def test_specifier_bounds():
    assert SpecifierSet(">=1.0,<2").contains(Version("1.5"))
    assert not SpecifierSet(">=1.0,<2").contains(Version("2.0"))
