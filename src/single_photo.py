"""Legacy compatibility alias; canonical implementation lives in cpv.vlm.single_photo."""

try:
    from ._compat_module import alias
except ImportError:
    from _compat_module import alias

_module = alias('cpv.vlm.single_photo', __name__)

if __name__ == "__main__":
    _module.main()
