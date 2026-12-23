def __getattr__(name):
    if name == "OfflineX402":
        from .adapter import OfflineX402
        return OfflineX402
    raise AttributeError(name)

__all__ = ["OfflineX402"]
