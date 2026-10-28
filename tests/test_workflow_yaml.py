"""GitHub rejects duplicate keys even though yaml.safe_load silently accepts them."""
from pathlib import Path
import pytest
import yaml


class UniqueLoader(yaml.SafeLoader):
    pass


def unique_mapping(loader, node, deep=False):
    values = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if key in values:
            raise ValueError(f"duplicate YAML key {key!r} at line {key_node.start_mark.line + 1}")
        values[key] = loader.construct_object(value_node, deep=deep)
    return values


UniqueLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, unique_mapping)


def test_duplicate_timeout_is_rejected():
    with pytest.raises(ValueError, match="duplicate YAML key"):
        yaml.load("timeout-minutes: 6\ntimeout-minutes: 6", Loader=UniqueLoader)


@pytest.mark.parametrize("path", sorted((Path(__file__).parents[1] / ".github/workflows").glob("*.yml")), ids=lambda p: p.name)
def test_workflows_have_no_duplicate_keys(path):
    yaml.load(path.read_text(encoding="utf-8"), Loader=UniqueLoader)
