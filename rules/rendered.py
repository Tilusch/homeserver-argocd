import yaml

BASE = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
STRING_TAGS = {"tag:yaml.org,2002:value", "tag:yaml.org,2002:timestamp"}


class Loader(BASE):
    pass


Loader.yaml_implicit_resolvers = {
    first: [(tag, pattern) for tag, pattern in resolvers if tag not in STRING_TAGS]
    for first, resolvers in BASE.yaml_implicit_resolvers.items()
}


def documents(text):
    return yaml.load_all(text, Loader=Loader)
