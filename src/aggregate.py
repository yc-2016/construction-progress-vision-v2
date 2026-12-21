"""Legacy compatibility alias; canonical implementation lives in cpv.domain.aggregate."""

try:
    from ._compat_module import alias
except ImportError:
    from _compat_module import alias

_module = alias('cpv.domain.aggregate', __name__)

if __name__ == "__main__":
    _module.main()
