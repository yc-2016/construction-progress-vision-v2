"""Legacy compatibility alias; canonical implementation lives in cpv.cli.run_compare."""

try:
    from ._compat_module import alias
except ImportError:
    from _compat_module import alias

_module = alias('cpv.cli.run_compare', __name__)

if __name__ == "__main__":
    _module.main()
