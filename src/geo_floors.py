"""Legacy compatibility alias; canonical implementation lives in cpv.cv.geo_floors."""

try:
    from ._compat_module import alias
except ImportError:
    from _compat_module import alias

_module = alias('cpv.cv.geo_floors', __name__)

if __name__ == "__main__":
    _module.main()
