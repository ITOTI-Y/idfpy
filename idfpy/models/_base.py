"""Base class for all EnergyPlus IDF object models."""

from __future__ import annotations

import types
import weakref
from typing import (
    Annotated,
    Any,
    ClassVar,
    Literal,
    Self,
    Union,
    get_args,
    get_origin,
    overload,
    override,
)

from pydantic import BaseModel, ConfigDict, PrivateAttr, model_validator


def _extract_literal_values(annotation: Any) -> list[str | int]:
    """Extract all string and int Literal values from a type annotation.

    Handles Union, Optional, Annotated wrappers.
    """
    origin = get_origin(annotation)
    args = get_args(annotation)

    if origin is Literal:
        return [a for a in args if isinstance(a, (str, int))]

    if origin is Union or isinstance(annotation, types.UnionType):
        result: list[str | int] = []
        for arg in get_args(annotation):
            result.extend(_extract_literal_values(arg))
        return result

    if origin is Annotated:
        return _extract_literal_values(args[0])

    return []


class IDFBaseModel(BaseModel):
    """Base class for all IDF object models.

    Provides common configuration and utility methods for IDF objects.

    Attributes:
        _idf_object_type: Class variable storing the original EnergyPlus object
            type name (e.g., "BuildingSurface:Detailed"). Override in subclasses.
    """

    model_config = ConfigDict(
        populate_by_name=True,
        extra='forbid',
        validate_assignment=True,
        str_strip_whitespace=True,
        defer_build=True,
    )

    _idf_object_type: ClassVar[str] = ''
    # Cached per-class: field_name -> {lowercase_value: canonical_value}
    _literal_case_maps: ClassVar[dict[str, dict[str, str | int]]] = {}
    # Cached per-class: field names whose type is list (extensible fields)
    _list_field_names: ClassVar[frozenset[str]] = frozenset()
    # Per-class: field names that are reference providers (triggers cascade on rename)
    _provider_fields: ClassVar[frozenset[str]] = frozenset()
    # Per-class cache: field names that reference other objects (see __setattr__)
    _consumer_field_names: ClassVar[frozenset[str]] = frozenset()
    _idf_ref: weakref.ref | None = PrivateAttr(default=None)
    _idf_obj_key: str = PrivateAttr(default='')

    @property
    def _idf(self) -> Any:
        """Get bound IDF container, or None if unbound."""
        if self._idf_ref is None:
            return None
        return self._idf_ref()

    def __setattr__(self, name: str, value: Any) -> None:
        if name in self.__class__._provider_fields:
            ref = getattr(self, '_idf_ref', None)
            idf = ref() if ref is not None else None
            if idf is not None:
                if value is None:
                    raise ValueError(
                        f"Cannot set provider field '{name}' to None on a "
                        f'bound {type(self).__name__}; remove the object first'
                    )
                old = getattr(self, name, None)
                if old != value:
                    idf._before_provider_change(self, name, old, value)
                    super().__setattr__(name, value)
                    idf._after_provider_change(self, name, value)
                    return
        elif name in self.__class__._get_consumer_field_names():
            ref = getattr(self, '_idf_ref', None)
            idf = ref() if ref is not None else None
            if idf is not None and getattr(self, name, None) != value:
                # Keep IDF.referencing() in step with the new reference.
                obj_type = self.idf_object_type()
                idf._unindex_consumer_refs(self, obj_type, self._idf_obj_key)
                super().__setattr__(name, value)
                idf._index_consumer_refs(self, obj_type, self._idf_obj_key)
                return
        super().__setattr__(name, value)

    @classmethod
    def _get_consumer_field_names(cls) -> frozenset[str]:
        """Get or build the cached set of reference (consumer) field names."""
        if '_consumer_field_names' not in cls.__dict__:
            from ._metadata import get_model_metadata

            cls._consumer_field_names = frozenset(
                get_model_metadata(cls).consumer_fields
            )
        return cls._consumer_field_names

    @classmethod
    def _get_list_field_names(cls) -> frozenset[str]:
        """Get or build the cached set of list-typed field names."""
        if '_list_field_names' not in cls.__dict__:
            names: set[str] = set()
            for field_name, field_info in cls.model_fields.items():
                origin = get_origin(field_info.annotation)
                if origin is list:
                    names.add(field_name)
                    continue
                # Handle list[X] | None, Annotated[list[X], ...], etc.
                args = get_args(field_info.annotation)
                if origin is Union or isinstance(
                    field_info.annotation, types.UnionType
                ):
                    for arg in args:
                        if get_origin(arg) is list:
                            names.add(field_name)
                            break
                elif origin is Annotated and args and get_origin(args[0]) is list:
                    names.add(field_name)
            cls._list_field_names = frozenset(names)
        return cls._list_field_names

    @classmethod
    def _get_literal_case_maps(cls) -> dict[str, dict[str, str | int]]:
        """Get or build the literal case-mapping cache for this class."""
        if '_literal_case_maps' not in cls.__dict__:
            maps: dict[str, dict[str, str | int]] = {}
            for field_name, field_info in cls.model_fields.items():
                literal_values = _extract_literal_values(field_info.annotation)
                if literal_values:
                    case_map: dict[str, str | int] = {}
                    for v in literal_values:
                        if isinstance(v, str):
                            case_map[v.lower()] = v
                        elif isinstance(v, int):
                            case_map[str(v)] = v
                    if case_map:
                        maps[field_name] = case_map
            cls._literal_case_maps = maps
        return cls._literal_case_maps

    @model_validator(mode='before')
    @classmethod
    def _normalize_literal_case(cls, data: Any) -> Any:
        """Normalize string values to match Literal field case.

        EnergyPlus IDF files are case-insensitive, but Pydantic Literal
        types require exact case. This validator maps input values to the
        correct case before validation.
        """
        if not isinstance(data, dict):
            return data

        literal_maps = cls._get_literal_case_maps()
        if not literal_maps:
            return data

        for field_name, case_map in literal_maps.items():
            value = data.get(field_name)
            if not isinstance(value, str):
                continue
            matched = case_map.get(value) or case_map.get(value.lower())
            if matched is not None:
                data[field_name] = matched

        return data

    @classmethod
    def idf_object_type(cls) -> str:
        """Get the EnergyPlus IDF object type name.

        Returns:
            Original object type name (e.g., "Zone", "BuildingSurface:Detailed").
        """
        return cls._idf_object_type

    @overload
    def referencing(
        self,
        consumer_type: str | None = None,
        *,
        strict: bool = True,
    ) -> list[IDFBaseModel]: ...
    @overload
    def referencing[T: IDFBaseModel](
        self,
        consumer_type: type[T],
        *,
        strict: bool = True,
    ) -> list[T]: ...
    def referencing(
        self,
        consumer_type: str | type[IDFBaseModel] | None = None,
        *,
        strict: bool = True,
    ) -> list[IDFBaseModel]:
        """Find objects that reference this object.

        Args:
            consumer_type: EnergyPlus object type string
                (e.g., "BuildingSurface:Detailed"), Python class name,
                model class, or None. When None, returns all objects
                across every type.
            strict: When True (default) raise UnknownObjectTypeError on
                unresolvable ``consumer_type``. Pass ``strict=False``
                for the legacy behavior of returning ``[]``.

        Returns:
            List of objects whose ref fields point to this object.

        Raises:
            RuntimeError: If not bound to an IDF container.
            UnknownObjectTypeError: When ``strict=True`` and the
                ``consumer_type`` cannot be resolved.
        """
        idf = self._idf
        if idf is None:
            raise RuntimeError('Not bound to IDF container')
        return idf._find_referencing(self, consumer_type, strict=strict)

    @overload
    def referenced(
        self,
        provider_type: str | None = None,
        *,
        strict: bool = True,
    ) -> list[IDFBaseModel]: ...
    @overload
    def referenced[T: IDFBaseModel](
        self,
        provider_type: type[T],
        *,
        strict: bool = True,
    ) -> list[T]: ...
    def referenced(
        self,
        provider_type: str | type[IDFBaseModel] | None = None,
        *,
        strict: bool = True,
    ) -> list[IDFBaseModel]:
        """Find objects referenced by this object.

        Args:
            provider_type: EnergyPlus object type string, Python class name,
                model class, or None. When None, returns referenced objects
                across every type.
            strict: When True (default) raise UnknownObjectTypeError on
                unresolvable ``provider_type``. Pass ``strict=False`` to
                return ``[]`` instead.

        Returns:
            Unique objects targeted by this object's ref fields.

        Raises:
            RuntimeError: If not bound to an IDF container.
            UnknownObjectTypeError: When ``strict=True`` and the
                ``provider_type`` cannot be resolved.
        """
        idf = self._idf
        if idf is None:
            raise RuntimeError('Not bound to IDF container')
        return idf._find_referenced(self, provider_type, strict=strict)

    # A copy is not stored in the original's IDF, so it starts unbound. Keeping
    # the weakref would let the copy read and rewrite that IDF's indexes.
    @override
    def __copy__(self) -> Self:
        new = super().__copy__()
        new._idf_ref = None
        return new

    @override
    def __deepcopy__(self, memo: dict[int, Any] | None = None) -> Self:
        new = super().__deepcopy__(memo)
        new._idf_ref = None
        return new

    def __getstate__(self) -> dict[str, Any]:
        state = super().__getstate__()
        private = (state.get('__pydantic_private__') or {}).copy()
        private.pop('_idf_ref', None)
        state['__pydantic_private__'] = private
        return state

    def __setstate__(self, state: dict[str, Any]) -> None:
        super().__setstate__(state)
        if self.__pydantic_private__ is None:
            self.__pydantic_private__ = {}
        self.__pydantic_private__.setdefault('_idf_ref', None)

    def to_idf_dict(self) -> dict[str, Any]:
        """Convert model to IDF-compatible dictionary.

        Exports all non-None fields with their original names.

        Returns:
            Dictionary suitable for IDF/epJSON serialization.
        """
        return self.model_dump(exclude_none=True, by_alias=True)
