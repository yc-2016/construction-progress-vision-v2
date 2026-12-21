"""CLI thin wrapper for the canonical single-photo implementation."""

from ..vlm.single_photo import main as _main


def main(argv=None):
    return _main(argv)


if __name__ == "__main__":
    main()
