"""CLI thin wrapper for the canonical summary implementation."""

from ..domain.summarize import main as _main


def main(argv=None):
    return _main(argv)


if __name__ == "__main__":
    main()
