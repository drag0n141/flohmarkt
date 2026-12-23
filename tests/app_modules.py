import importlib
import sys


class AppModules:
    __slots__ = ()

    def __init__(self):
        importlib.import_module("app")

    @staticmethod
    def _holders(name):
        return [
            module
            for key, module in sorted(sys.modules.items())
            if key.startswith("flohmarkt.") and name in vars(module)
        ]

    def __getattr__(self, name):
        holders = self._holders(name)
        if not holders:
            raise AttributeError(name)
        return getattr(holders[0], name)

    def __setattr__(self, name, value):
        holders = self._holders(name)
        if not holders:
            raise AttributeError(name)
        for module in holders:
            setattr(module, name, value)
