REGISTRY = {}


def register(name):
    def decorate(module):
        if name in REGISTRY:
            raise ValueError(f"module already registered: {name}")
        REGISTRY[name] = module
        return module

    return decorate


def build_enabled(config):
    return [REGISTRY[name](config) for name in config["modules"]]
