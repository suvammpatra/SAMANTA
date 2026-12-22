import click
from packaging.specifiers import LegacySpecifier, SpecifierSet
from packaging.version import LegacyVersion, Version, parse

v = parse("1.0")
legacy = LegacyVersion("weird")
spec = LegacySpecifier("==weird")
ok = SpecifierSet(">=1").contains(Version("2"))


@click.command()
@click.option("--n", autocompletion=None)
def main(n):
    width, _ = click.get_terminal_size()
    click.echo(width)


@click.group()
def cli():
    pass


@cli.resultcallback()
def done(result):
    pass
