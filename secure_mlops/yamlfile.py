"""Read a reviewed settings file the way its reviewer read it.

`yaml.safe_load` keeps the last of two equal keys without a word, so a reviewer who read the first value approved a
different setting from the one the pipeline then uses. Every settings file the pipeline acts on is read here instead:
a key repeated in the same mapping, at any depth, is refused, and so is text that is not YAML at all, with the file
named in the message rather than a parser traceback.
"""
from __future__ import annotations

from collections.abc import Hashable

import yaml


class RepeatedKey(yaml.YAMLError):
    def __init__(self, key):
        super().__init__(f"{key} is set twice")
        self.key = key


class _Loader(yaml.SafeLoader):
    pass


def _mapping(loader: _Loader, node: yaml.MappingNode):
    seen = set()
    for key_node, _ in node.value:
        if key_node.tag == "tag:yaml.org,2002:merge":      # "<<": construct_mapping merges it; nothing builds it alone
            key = "<<"
        else:
            key = loader.construct_object(key_node, deep=True)
        if isinstance(key, Hashable):          # an unhashable key is refused by the constructor itself
            if key in seen:
                raise RepeatedKey(key)
            seen.add(key)
    return loader.construct_mapping(node, deep=True)


_Loader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _mapping)


def parse(text: str, source: str, error: type[Exception] = ValueError):
    """The YAML document in text, or `error` naming source when it is not YAML or repeats a key."""
    loader = _Loader(text)                     # SafeLoader's constructors only: no Python objects are built
    try:
        return loader.get_single_data()
    except RepeatedKey as exc:                 # the last one would win silently
        raise error(f"{source}: {exc.key} is set twice; keep one") from exc
    except yaml.YAMLError as exc:              # not a ValueError, so a command would print a traceback
        raise error(f"{source}: not valid YAML: {' '.join(str(exc).split())}") from exc
    # PyYAML turns a value into a date or a number with Python's own constructors and lets what they raise through:
    # 2027-02-30, !!bool maybe, !!timestamp soon. Lists nested past Python's stack end in a RecursionError.
    except (ValueError, KeyError, AttributeError, RecursionError) as exc:
        raise error(f"{source}: holds a value that cannot be read ({type(exc).__name__}: {str(exc)[:80]})") from exc
    finally:
        loader.dispose()
