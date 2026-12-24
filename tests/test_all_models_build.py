import importlib
import pkgutil

import idfpy.models as models
from idfpy.models._base import IDFBaseModel


def iter_subclasses(cls: type[IDFBaseModel]):
    for sub in cls.__subclasses__():
        yield sub
        yield from iter_subclasses(sub)


def test_all_models_build() -> None:
    for info in pkgutil.iter_modules(models.__path__):
        importlib.import_module(f'{models.__name__}.{info.name}')
    for cls in set(iter_subclasses(IDFBaseModel)):
        cls.model_rebuild()
        assert cls.__pydantic_complete__, cls.__name__
