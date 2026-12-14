import yaml

BASE = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
VALUE_TAG = "tag:yaml.org,2002:value"


class Loader(BASE):
    pass


Loader.yaml_implicit_resolvers = {
    first: [(tag, pattern) for tag, pattern in resolvers if tag != VALUE_TAG]
    for first, resolvers in BASE.yaml_implicit_resolvers.items()
}


def documents(text):
    return yaml.load_all(text, Loader=Loader)
