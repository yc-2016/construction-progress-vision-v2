"""Legacy compatibility alias; canonical implementation lives in cpv.cli.probe_thinking."""

try:
    from ._compat_module import alias
except ImportError:
    from _compat_module import alias

_module = alias('cpv.cli.probe_thinking', __name__)

if __name__ == "__main__":
    _module.main()
