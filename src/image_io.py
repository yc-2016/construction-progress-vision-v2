"""Legacy compatibility alias; canonical implementation lives in cpv.cv.image_io."""

try:
    from ._compat_module import alias
except ImportError:
    from _compat_module import alias

_module = alias('cpv.cv.image_io', __name__)

if __name__ == "__main__":
    _module.main()
