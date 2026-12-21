"""Legacy compatibility alias; canonical implementation lives in cpv.domain.results."""

try:
    from ._compat_module import alias
except ImportError:
    from _compat_module import alias

_module = alias('cpv.domain.results', __name__)

if __name__ == "__main__":
    _module.main()
