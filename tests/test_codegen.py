"""Tests for the model code generator."""

import pytest
from pydantic import TypeAdapter, ValidationError

from idfpy.codegen.field_parser import FieldParser
from idfpy.codegen.template_filters import python_type_filter
from idfpy.models import FanComponentModel


def test_anyof_number_branch_keeps_bounds():
    spec = FieldParser().parse_field(
        'flow',
        {
            'anyOf': [
                {'type': 'number', 'exclusiveMinimum': 0.0, 'maximum': 10.0},
                {'type': 'string', 'enum': ['Autosize']},
            ]
        },
    )
    spec.required = True

    assert python_type_filter(spec) == (
        "Annotated[float, Le(10.0), Gt(0.0)] | Literal['Autosize']"
    )


def test_array_number_items_keep_bounds():
    spec = FieldParser().parse_field(
        'fractions',
        {
            'type': 'array',
            'items': {'type': 'number', 'minimum': 0.0, 'exclusiveMaximum': 1.0},
        },
    )
    spec.required = True

    assert python_type_filter(spec) == 'list[Annotated[float, Ge(0.0), Lt(1.0)]]'


def test_generated_anyof_field_enforces_bound():
    field = FanComponentModel.model_fields['belt_maximum_torque']
    adapter = TypeAdapter(field.rebuild_annotation())

    assert adapter.validate_python(5.0) == 5.0
    assert adapter.validate_python('Autosize') == 'Autosize'
    with pytest.raises(ValidationError, match='greater than 0'):
        adapter.validate_python(0.0)
