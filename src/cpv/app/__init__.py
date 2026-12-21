"""Application service and workbench."""

__all__ = ["app"]


def __getattr__(name):
    if name == "app":
        from .service import app
        return app
    raise AttributeError(name)
