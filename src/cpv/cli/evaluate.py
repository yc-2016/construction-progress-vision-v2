"""CLI thin wrapper for the canonical evaluation implementation."""

from ..domain.evaluate import main as _main


def main(argv=None):
    return _main(argv)


if __name__ == "__main__":
    main()
