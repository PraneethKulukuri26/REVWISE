import pytest

from packages.contracts.evaluation import GoldSet, load_gold_set
from packages.domain.corpus import Corpus


@pytest.fixture(scope="session")
def corpus() -> Corpus:
    return Corpus()


@pytest.fixture(scope="session")
def gold() -> GoldSet:
    return load_gold_set()
