"""Legacy compatibility alias; canonical implementation lives in cpv.app.archive."""

try:
    from ._compat_module import alias
except ImportError:
    from _compat_module import alias

_module = alias('cpv.app.archive', __name__)

if __name__ == "__main__":
    _module.main()
