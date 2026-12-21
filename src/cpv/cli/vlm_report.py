"""CLI thin wrapper for the canonical VLM report implementation."""

from ..vlm.report import main as _main


def main(argv=None):
    return _main(argv)


if __name__ == "__main__":
    main()
