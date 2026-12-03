"""Property-based tests for API Schema models (api/schemas/).

Uses Hypothesis to verify correctness properties across arbitrary inputs.
验证 Pydantic Schema 模型的通用正确性属性。
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Tuple, Type

import pytest
from hypothesis import given, settings, assume
from hypothesis import strategies as st
from pydantic import BaseModel, ValidationError

from api.schemas import (
    # Enums
    CalibrationColorMode,
    ColorMode,
    ExtractorPage,
    ModelingMode,
    StructureMode,
    AutoHeightMode,
    # Models
    CalibrationGenerateRequest,
    ColorMergePreviewRequest,
    ColorReplaceRequest,
    ColorReplacementItem,
    ConvertBatchRequest,
    ConvertGenerateRequest,
    ConvertPreviewRequest,
    ExtractorExtractRequest,
    FridgeMagnetItem,
    ExtractorManualFixRequest,
    LargeFormatConvertGenerateRequest,
)

# ---------------------------------------------------------------------------
# Hypothesis strategies for enum types
# ---------------------------------------------------------------------------

st_color_mode = st.sampled_from(list(ColorMode))
st_modeling_mode = st.sampled_from(list(ModelingMode))
st_structure_mode = st.sampled_from(list(StructureMode))
st_auto_height_mode = st.sampled_from(list(AutoHeightMode))
st_calibration_color_mode = st.sampled_from(list(CalibrationColorMode))
st_extractor_page = st.sampled_from(list(ExtractorPage))
st_backing_thickness = st.floats(
    min_value=0.4,
    max_value=3.5,
    allow_nan=False,
    allow_infinity=False,
)

# ---------------------------------------------------------------------------
# Hypothesis strategies for hex color strings
# ---------------------------------------------------------------------------

st_hex_color = st.from_regex(r"#[0-9a-f]{6}", fullmatch=True)

# ---------------------------------------------------------------------------
# Hypothesis strategies for valid model instances
# ---------------------------------------------------------------------------

st_non_empty_str = st.text(min_size=1, max_size=50).filter(lambda s: s.strip() != "")


@st.composite
def st_convert_preview_request(draw: st.DrawFn) -> ConvertPreviewRequest:
    """Generate a valid ConvertPreviewRequest instance."""
    return ConvertPreviewRequest(
        lut_name=draw(st_non_empty_str),
        target_width_mm=draw(st.floats(min_value=10, max_value=400, allow_nan=False)),
        color_mode=draw(st_color_mode),
        modeling_mode=draw(st_modeling_mode),
        quantize_colors=draw(st.integers(min_value=8, max_value=256)),
        enable_cleanup=draw(st.booleans()),
        enable_outline=draw(st.booleans()),
        outline_width=draw(st.floats(min_value=0.5, max_value=10.0, allow_nan=False)),
    )


@st.composite
def st_color_replacement_item(draw: st.DrawFn) -> ColorReplacementItem:
    """Generate a valid ColorReplacementItem instance."""
    return ColorReplacementItem(
        quantized_hex=draw(st_hex_color),
        matched_hex=draw(st_hex_color),
        replacement_hex=draw(st_hex_color),
    )


@st.composite
def st_fridge_magnet_item(draw: st.DrawFn) -> FridgeMagnetItem:
    """Generate a valid FridgeMagnetItem instance."""
    shape = draw(st.sampled_from(["round", "rect"]))
    common_kwargs = {
        "id": draw(st_non_empty_str),
        "shape": shape,
        "preset_key": draw(st_non_empty_str),
        "thickness_mm": draw(st.floats(min_value=0.1, max_value=9.6, allow_nan=False)),
        "center_x_mm": draw(st.floats(min_value=-500.0, max_value=500.0, allow_nan=False)),
        "center_y_mm": draw(st.floats(min_value=-500.0, max_value=500.0, allow_nan=False)),
    }
    if shape == "round":
        return FridgeMagnetItem(
            **common_kwargs,
            diameter_mm=draw(st.floats(min_value=0.1, max_value=100.0, allow_nan=False)),
            width_mm=None,
            height_mm=None,
        )

    return FridgeMagnetItem(
        **common_kwargs,
        diameter_mm=None,
        width_mm=draw(st.floats(min_value=0.1, max_value=100.0, allow_nan=False)),
        height_mm=draw(st.floats(min_value=0.1, max_value=100.0, allow_nan=False)),
    )


@st.composite
def st_convert_generate_request(draw: st.DrawFn) -> ConvertGenerateRequest:
    """Generate a valid ConvertGenerateRequest instance."""
    cloisonne = draw(st.booleans())
    wire_width = draw(st.floats(min_value=0.2, max_value=1.2, allow_nan=False))
    nozzles = [n for n in (0.2, 0.4) if not cloisonne or 1.125 * n <= 2.2 * wire_width]
    return ConvertGenerateRequest(
        lut_name=draw(st_non_empty_str),
        target_width_mm=draw(st.floats(min_value=10, max_value=400, allow_nan=False)),
        spacer_thick=draw(st.floats(min_value=0.2, max_value=10.0, allow_nan=False)),
        structure_mode=draw(st_structure_mode),
        color_mode=draw(st_color_mode),
        modeling_mode=draw(st_modeling_mode),
        quantize_colors=draw(st.integers(min_value=8, max_value=256)),
        enable_cleanup=draw(st.booleans()),
        separate_backing=draw(st.booleans()),
        add_loop=draw(st.booleans()),
        loop_width=draw(st.floats(min_value=2, max_value=10, allow_nan=False)),
        loop_length=draw(st.floats(min_value=4, max_value=15, allow_nan=False)),
        loop_hole=draw(st.floats(min_value=1, max_value=5, allow_nan=False)),
        loop_pos=draw(
            st.none()
            | st.tuples(
                st.floats(allow_nan=False, allow_infinity=False),
                st.floats(allow_nan=False, allow_infinity=False),
            )
        ),
        enable_fridge_magnet=draw(st.booleans()),
        fridge_magnets=draw(st.lists(st_fridge_magnet_item(), max_size=3)),
        enable_relief=draw(st.booleans()),
        color_height_map=draw(
            st.none()
            | st.dictionaries(
                st_hex_color,
                st.floats(min_value=0, max_value=20, allow_nan=False),
                max_size=5,
            )
        ),
        heightmap_max_height=draw(st.floats(min_value=0.08, max_value=25.0, allow_nan=False)),
        enable_outline=draw(st.booleans()),
        outline_width=draw(st.floats(min_value=0.5, max_value=10.0, allow_nan=False)),
        enable_cloisonne=cloisonne,
        wire_width_mm=wire_width,
        nozzle_size=str(draw(st.sampled_from(nozzles))),
        wire_height_mm=draw(st.floats(min_value=0.04, max_value=1.0, allow_nan=False)),
        enable_coating=draw(st.booleans()),
        coating_height_mm=draw(st.floats(min_value=0.04, max_value=0.12, allow_nan=False)),
        replacement_regions=draw(
            st.none()
            | st.lists(
                st_color_replacement_item(),
                max_size=3,
            )
        ),
        free_color_set=draw(st.none() | st.frozensets(st_hex_color, max_size=3)),
    )


@st.composite
def st_convert_batch_request(draw: st.DrawFn) -> ConvertBatchRequest:
    """Generate a valid ConvertBatchRequest instance."""
    return ConvertBatchRequest(params=draw(st_convert_generate_request()))


@st.composite
def st_color_replace_request(draw: st.DrawFn) -> ColorReplaceRequest:
    """Generate a valid ColorReplaceRequest instance."""
    return ColorReplaceRequest(
        session_id=draw(st_non_empty_str),
        selected_color=draw(st_hex_color),
        replacement_color=draw(st_hex_color),
    )


@st.composite
def st_color_merge_preview_request(draw: st.DrawFn) -> ColorMergePreviewRequest:
    """Generate a valid ColorMergePreviewRequest instance."""
    return ColorMergePreviewRequest(
        session_id=draw(st_non_empty_str),
        merge_enable=draw(st.booleans()),
        merge_threshold=draw(st.floats(min_value=0.1, max_value=5.0, allow_nan=False)),
        merge_max_distance=draw(st.integers(min_value=5, max_value=50)),
    )


@st.composite
def st_extractor_extract_request(draw: st.DrawFn) -> ExtractorExtractRequest:
    """Generate a valid ExtractorExtractRequest instance."""
    corner_points = [
        draw(st.tuples(st.integers(min_value=0, max_value=5000), st.integers(min_value=0, max_value=5000)))
        for _ in range(4)
    ]
    return ExtractorExtractRequest(
        color_mode=draw(st_calibration_color_mode),
        corner_points=corner_points,
        offset_x=draw(st.integers(min_value=-30, max_value=30)),
        offset_y=draw(st.integers(min_value=-30, max_value=30)),
        zoom=draw(st.floats(min_value=0.8, max_value=1.2, allow_nan=False)),
        distortion=draw(st.floats(min_value=-0.2, max_value=0.2, allow_nan=False)),
        vignette_correction=draw(st.booleans()),
        page=draw(st_extractor_page),
        eight_color_full_export=draw(st.booleans()),
    )


@st.composite
def st_extractor_manual_fix_request(draw: st.DrawFn) -> ExtractorManualFixRequest:
    """Generate a valid ExtractorManualFixRequest instance."""
    return ExtractorManualFixRequest(
        lut_path=draw(st_non_empty_str),
        cell_coord=draw(
            st.tuples(
                st.integers(min_value=0, max_value=100),
                st.integers(min_value=0, max_value=100),
            )
        ),
        override_color=draw(st_hex_color),
    )


@st.composite
def st_calibration_generate_request(draw: st.DrawFn) -> CalibrationGenerateRequest:
    """Generate a valid CalibrationGenerateRequest instance."""
    return CalibrationGenerateRequest(
        color_mode=draw(st_calibration_color_mode),
        block_size=draw(st.floats(min_value=3, max_value=10, allow_nan=False)),
        gap=draw(st.floats(min_value=0.4, max_value=2.0, allow_nan=False)),
        backing_thickness=draw(st_backing_thickness),
        eight_color_full_export=draw(st.booleans()),
    )


# ---------------------------------------------------------------------------
# Combined strategy: any valid schema instance
# ---------------------------------------------------------------------------

st_any_schema = (
    st_convert_preview_request()
    | st_convert_generate_request()
    | st_convert_batch_request()
    | st_color_replace_request()
    | st_color_merge_preview_request()
    | st_extractor_extract_request()
    | st_extractor_manual_fix_request()
    | st_calibration_generate_request()
    | st_color_replacement_item()
    | st_fridge_magnet_item()
)


# ===========================================================================
# Property 1: Schema Serialization Round-Trip
# Feature: fastapi-backend-scaffold, Property 1: Schema 搴忓垪鍖?Round-Trip
# ===========================================================================


# **Validates: Requirements 11.1**
@given(instance=st_any_schema)
@settings(max_examples=100)
def test_schema_serialization_round_trip(instance: BaseModel) -> None:
    """Property 1: For any valid Schema instance, serializing to JSON via
    model_dump_json() and deserializing via model_validate_json() should
    produce an equivalent model object.

    **Validates: Requirements 11.1**
    """
    json_str = instance.model_dump_json()
    restored = type(instance).model_validate_json(json_str)
    assert instance == restored, (
        f"Round-trip failed for {type(instance).__name__}: " f"original={instance!r}, restored={restored!r}"
    )


# ===========================================================================
# Property 2: Valid Data Passes Validation
# Feature: fastapi-backend-scaffold, Property 2: 有效数据验证通过
# ===========================================================================


# **Validates: Requirements 3.6**
@given(instance=st_any_schema)
@settings(max_examples=100)
def test_valid_data_passes_validation(instance: BaseModel) -> None:
    """Property 2: For any randomly generated data dict that conforms to field
    constraints (type, range, enum values), instantiating any Schema model
    should succeed without raising ValidationError.

    **Validates: Requirements 3.6**
    """
    # The instance was already created successfully by the strategy.
    # Re-validate from dict to confirm model_validate also works.
    data = instance.model_dump()
    try:
        restored = type(instance).model_validate(data)
    except ValidationError as exc:
        raise AssertionError(f"Valid data rejected for {type(instance).__name__}: {exc}") from exc
    assert restored == instance


# ===========================================================================
# Property 3: Out-of-Range Values Are Rejected
# Feature: fastapi-backend-scaffold, Property 3: 超出范围值被拒绝
# ===========================================================================

# Table of (Model, field_name, min_val, max_val) for constrained numeric fields
CONSTRAINED_FIELDS: List[Tuple[Type[BaseModel], str, float, float]] = [
    (ConvertPreviewRequest, "target_width_mm", 0.5, 9999),
    (ConvertGenerateRequest, "target_width_mm", 0.5, 9999),
    (ConvertPreviewRequest, "quantize_colors", 8, 8192),
    (ConvertPreviewRequest, "svg_pixels_per_mm", 2.0, 50.0),
    (ConvertGenerateRequest, "spacer_thick", 0.2, 10.0),
    (ConvertGenerateRequest, "svg_pixels_per_mm", 2.0, 50.0),
    (ConvertGenerateRequest, "loop_width", 2, 10),
    (ConvertGenerateRequest, "loop_length", 4, 15),
    (ConvertGenerateRequest, "loop_hole", 1, 5),
    (ConvertGenerateRequest, "heightmap_max_height", 0.08, 25.0),
    (ConvertGenerateRequest, "outline_width", 0.5, 10.0),
    (ConvertGenerateRequest, "wire_width_mm", 0.2, 1.2),
    (ConvertGenerateRequest, "wire_height_mm", 0.04, 1.0),
    (ConvertGenerateRequest, "coating_height_mm", 0.04, 0.12),
    (ColorMergePreviewRequest, "merge_threshold", 0.1, 5.0),
    (ColorMergePreviewRequest, "merge_max_distance", 5, 50),
    (ExtractorExtractRequest, "zoom", 0.8, 1.2),
    (ExtractorExtractRequest, "distortion", -0.2, 0.2),
    (ExtractorExtractRequest, "offset_x", -30, 30),
    (ExtractorExtractRequest, "offset_y", -30, 30),
    (CalibrationGenerateRequest, "block_size", 3, 10),
    (CalibrationGenerateRequest, "gap", 0.4, 2.0),
    (CalibrationGenerateRequest, "backing_thickness", 0.4, 3.5),
]


@pytest.mark.parametrize(
    "model_cls",
    [
        ConvertPreviewRequest,
        ConvertGenerateRequest,
        LargeFormatConvertGenerateRequest,
    ],
)
def test_converter_target_width_accepts_workshop_boundary(
    model_cls: Type[BaseModel],
) -> None:
    request = model_cls(lut_name="test_lut", target_width_mm=0.5)
    assert request.target_width_mm == 0.5

    with pytest.raises(ValidationError):
        model_cls(lut_name="test_lut", target_width_mm=0.499999)


def _build_minimal_valid_data(model_cls: Type[BaseModel]) -> Dict[str, Any]:
    """Build a minimal valid data dict for a model using only required fields
    and sensible defaults for the rest.
    """
    if model_cls is ConvertPreviewRequest:
        return {"lut_name": "test_lut"}
    elif model_cls is ConvertGenerateRequest:
        return {"lut_name": "test_lut"}
    elif model_cls is ColorMergePreviewRequest:
        return {"session_id": "test_session"}
    elif model_cls is ExtractorExtractRequest:
        return {"corner_points": [(0, 0), (100, 0), (100, 100), (0, 100)]}
    elif model_cls is CalibrationGenerateRequest:
        return {}
    return {}


def test_convert_generate_request_accepts_total_relief_height_limit() -> None:
    """ConvertGenerateRequest should allow the UI's max backing plus relief height."""
    request = ConvertGenerateRequest(lut_name="test_lut", heightmap_max_height=25.0)

    assert request.heightmap_max_height == 25.0


def test_convert_generate_request_rejects_relief_height_above_total_limit() -> None:
    """ConvertGenerateRequest should reject total relief heights above the UI maximum."""
    with pytest.raises(ValidationError):
        ConvertGenerateRequest(lut_name="test_lut", heightmap_max_height=25.01)


@pytest.mark.parametrize("model_cls", [ConvertPreviewRequest, ConvertGenerateRequest])
def test_svg_pixels_per_mm_requires_tenth_step(model_cls: Type[BaseModel]) -> None:
    """SVG raster density accepts one decimal place and rejects finer steps."""
    request = model_cls(lut_name="test_lut", svg_pixels_per_mm=25.5)
    assert request.svg_pixels_per_mm == 25.5

    with pytest.raises(ValidationError):
        model_cls(lut_name="test_lut", svg_pixels_per_mm=25.55)


# **Validates: Requirements 3.7, 5.3**
@given(data=st.data())
@settings(max_examples=100)
def test_out_of_range_values_rejected(data: st.DataObject) -> None:
    """Property 3: For any numeric field with ge/le constraints, providing a
    value outside that range should raise ValidationError.

    **Validates: Requirements 3.7, 5.3**
    """
    model_cls, field_name, min_val, max_val = data.draw(st.sampled_from(CONSTRAINED_FIELDS))

    # Decide whether to go below min or above max
    go_below = data.draw(st.booleans())

    if go_below:
        # Generate a value strictly below min_val
        if isinstance(min_val, float):
            bad_value = data.draw(st.floats(max_value=min_val, exclude_max=True, allow_nan=False, allow_infinity=False))
        else:
            bad_value = data.draw(st.integers(max_value=int(min_val) - 1))
    else:
        # Generate a value strictly above max_val
        if isinstance(max_val, float):
            bad_value = data.draw(st.floats(min_value=max_val, exclude_min=True, allow_nan=False, allow_infinity=False))
        else:
            bad_value = data.draw(st.integers(min_value=int(max_val) + 1))

    valid_data = _build_minimal_valid_data(model_cls)
    valid_data[field_name] = bad_value

    with pytest.raises(ValidationError):
        model_cls(**valid_data)


# ===========================================================================
# Property 5: Enum Field String Serialization
# Feature: fastapi-backend-scaffold, Property 5: 枚举字段字符串序列化
# ===========================================================================

# Models that contain enum fields and their enum field names
ENUM_FIELD_MAP: Dict[str, List[str]] = {
    "ConvertPreviewRequest": ["color_mode", "modeling_mode"],
    "ConvertGenerateRequest": ["color_mode", "modeling_mode", "structure_mode"],
    "ExtractorExtractRequest": ["color_mode", "page"],
    "CalibrationGenerateRequest": ["color_mode"],
}

# Strategies for models with enum fields
st_models_with_enums = (
    st_convert_preview_request()
    | st_convert_generate_request()
    | st_extractor_extract_request()
    | st_calibration_generate_request()
)


# **Validates: Requirements 11.2**
@given(instance=st_models_with_enums)
@settings(max_examples=100)
def test_enum_field_string_serialization(instance: BaseModel) -> None:
    """Property 5: For any Schema instance containing enum fields, the
    serialized JSON should have string values for enum fields (not integers
    or enum names).

    **Validates: Requirements 11.2**
    """
    json_str = instance.model_dump_json()
    parsed = json.loads(json_str)

    model_name = type(instance).__name__
    enum_fields = ENUM_FIELD_MAP.get(model_name, [])

    for field_name in enum_fields:
        value = parsed[field_name]
        assert isinstance(value, str), (
            f"{model_name}.{field_name} serialized as {type(value).__name__} " f"({value!r}), expected str"
        )
        # Ensure it's the enum *value* (e.g. "4-Color"), not the enum *name*
        # (e.g. "FOUR_COLOR")
        field_obj = instance.__class__.model_fields[field_name]
        enum_cls = field_obj.annotation
        # Check value is one of the enum's string values
        valid_values = [e.value for e in enum_cls]
        assert value in valid_values, (
            f"{model_name}.{field_name} = {value!r} is not a valid enum value. " f"Expected one of: {valid_values}"
        )


# ===========================================================================
# Property 6: Optional Field Default Values
# Feature: fastapi-backend-scaffold, Property 6: Optional 字段默认值填充
# ===========================================================================

# (model_class, required_only_kwargs, field_name, expected_default)
OPTIONAL_DEFAULTS: List[Tuple[Type[BaseModel], Dict[str, Any], str, Any]] = [
    # ConvertPreviewRequest
    (ConvertPreviewRequest, {"lut_name": "x"}, "target_width_mm", 60.0),
    (ConvertPreviewRequest, {"lut_name": "x"}, "quantize_colors", 48),
    (ConvertPreviewRequest, {"lut_name": "x"}, "enable_cleanup", True),
    (ConvertPreviewRequest, {"lut_name": "x"}, "enable_outline", False),
    (ConvertPreviewRequest, {"lut_name": "x"}, "outline_width", 2.0),
    (ConvertPreviewRequest, {"lut_name": "x"}, "svg_pixels_per_mm", 10.0),
    # ConvertGenerateRequest
    (ConvertGenerateRequest, {"lut_name": "x"}, "target_width_mm", 60.0),
    (ConvertGenerateRequest, {"lut_name": "x"}, "svg_pixels_per_mm", 10.0),
    (ConvertGenerateRequest, {"lut_name": "x"}, "spacer_thick", 1.2),
    (ConvertGenerateRequest, {"lut_name": "x"}, "add_loop", False),
    (ConvertGenerateRequest, {"lut_name": "x"}, "loop_width", 4.0),
    (ConvertGenerateRequest, {"lut_name": "x"}, "loop_length", 8.0),
    (ConvertGenerateRequest, {"lut_name": "x"}, "loop_hole", 2.5),
    (ConvertGenerateRequest, {"lut_name": "x"}, "loop_pos", None),
    (ConvertGenerateRequest, {"lut_name": "x"}, "enable_fridge_magnet", False),
    (ConvertGenerateRequest, {"lut_name": "x"}, "fridge_magnets", []),
    (ConvertGenerateRequest, {"lut_name": "x"}, "enable_relief", False),
    (ConvertGenerateRequest, {"lut_name": "x"}, "heightmap_max_height", 5.0),
    (ConvertGenerateRequest, {"lut_name": "x"}, "enable_outline", False),
    (ConvertGenerateRequest, {"lut_name": "x"}, "outline_width", 2.0),
    (ConvertGenerateRequest, {"lut_name": "x"}, "enable_cloisonne", False),
    (ConvertGenerateRequest, {"lut_name": "x"}, "wire_width_mm", 0.4),
    (ConvertGenerateRequest, {"lut_name": "x"}, "wire_height_mm", 0.4),
    (ConvertGenerateRequest, {"lut_name": "x"}, "enable_coating", False),
    (ConvertGenerateRequest, {"lut_name": "x"}, "coating_height_mm", 0.08),
    (ConvertGenerateRequest, {"lut_name": "x"}, "replacement_regions", None),
    (ConvertGenerateRequest, {"lut_name": "x"}, "free_color_set", None),
    # ColorMergePreviewRequest
    (ColorMergePreviewRequest, {"session_id": "s"}, "merge_enable", True),
    (ColorMergePreviewRequest, {"session_id": "s"}, "merge_threshold", 0.5),
    (ColorMergePreviewRequest, {"session_id": "s"}, "merge_max_distance", 20),
    # CalibrationGenerateRequest
    (CalibrationGenerateRequest, {}, "block_size", 5),
    (CalibrationGenerateRequest, {}, "gap", 0.84),
    (CalibrationGenerateRequest, {}, "eight_color_full_export", False),
    # ExtractorExtractRequest
    (ExtractorExtractRequest, {"corner_points": [(0, 0), (100, 0), (100, 100), (0, 100)]}, "eight_color_full_export", False),
]


# **Validates: Requirements 11.3**
@given(data=st.data())
@settings(max_examples=100)
def test_optional_field_default_values(data: st.DataObject) -> None:
    """Property 6: For any Schema model, creating an instance with only
    required fields should fill all Optional fields with their defined
    default values.

    **Validates: Requirements 11.3**
    """
    model_cls, required_kwargs, field_name, expected = data.draw(st.sampled_from(OPTIONAL_DEFAULTS))

    # Randomize the required field values to add variety
    if "lut_name" in required_kwargs:
        required_kwargs = {
            "lut_name": data.draw(st_non_empty_str),
        }
    elif "session_id" in required_kwargs:
        required_kwargs = {
            "session_id": data.draw(st_non_empty_str),
        }

    instance = model_cls(**required_kwargs)
    actual = getattr(instance, field_name)

    assert actual == expected, f"{model_cls.__name__}.{field_name}: expected default {expected!r}, " f"got {actual!r}"


def test_fridge_magnet_item_accepts_round_shape() -> None:
    """Round fridge magnets should accept only the round-specific diameter field."""

    item = FridgeMagnetItem(
        id="round-1",
        shape="round",
        preset_key="round-18",
        diameter_mm=18.0,
        width_mm=None,
        height_mm=None,
        thickness_mm=2.0,
        center_x_mm=12.5,
        center_y_mm=8.0,
    )

    assert item.shape == "round"
    assert item.diameter_mm == 18.0
    assert item.width_mm is None
    assert item.height_mm is None


def test_fridge_magnet_item_accepts_rect_shape() -> None:
    """Rect fridge magnets should accept only the rect-specific width/height fields."""

    item = FridgeMagnetItem(
        id="rect-1",
        shape="rect",
        preset_key="rect-20x10",
        diameter_mm=None,
        width_mm=20.0,
        height_mm=10.0,
        thickness_mm=2.0,
        center_x_mm=3.0,
        center_y_mm=4.0,
    )

    assert item.shape == "rect"
    assert item.diameter_mm is None
    assert item.width_mm == 20.0
    assert item.height_mm == 10.0


def test_fridge_magnet_item_rejects_round_without_diameter() -> None:
    """Round fridge magnets should reject missing diameter values."""

    with pytest.raises(ValidationError):
        FridgeMagnetItem(
            id="round-missing",
            shape="round",
            preset_key="round-missing",
            diameter_mm=None,
            width_mm=None,
            height_mm=None,
            thickness_mm=2.0,
            center_x_mm=0.0,
            center_y_mm=0.0,
        )


def test_fridge_magnet_item_rejects_round_with_rect_dimensions() -> None:
    """Round fridge magnets should reject width/height values."""

    with pytest.raises(ValidationError):
        FridgeMagnetItem(
            id="round-with-rect-dims",
            shape="round",
            preset_key="round-invalid",
            diameter_mm=18.0,
            width_mm=20.0,
            height_mm=10.0,
            thickness_mm=2.0,
            center_x_mm=0.0,
            center_y_mm=0.0,
        )


def test_fridge_magnet_item_rejects_rect_without_width_and_height() -> None:
    """Rect fridge magnets should reject missing width/height values."""

    with pytest.raises(ValidationError):
        FridgeMagnetItem(
            id="rect-missing",
            shape="rect",
            preset_key="rect-missing",
            diameter_mm=None,
            width_mm=None,
            height_mm=None,
            thickness_mm=2.0,
            center_x_mm=0.0,
            center_y_mm=0.0,
        )


def test_fridge_magnet_item_rejects_rect_with_round_diameter() -> None:
    """Rect fridge magnets should reject diameter values."""

    with pytest.raises(ValidationError):
        FridgeMagnetItem(
            id="rect-with-round-diameter",
            shape="rect",
            preset_key="rect-invalid",
            diameter_mm=18.0,
            width_mm=20.0,
            height_mm=10.0,
            thickness_mm=2.0,
            center_x_mm=0.0,
            center_y_mm=0.0,
        )


def test_convert_generate_request_defaults_fridge_magnet_fields() -> None:
    """ConvertGenerateRequest should keep fridge-magnet fields backward compatible by default."""

    request = ConvertGenerateRequest(lut_name="test-lut")

    assert request.enable_fridge_magnet is False
    assert request.fridge_magnets == []


@pytest.mark.parametrize("thickness_mm", [float("inf"), 9.61, 1_000_000.0])
def test_fridge_magnet_item_rejects_thickness_beyond_10_mm_backing(
    thickness_mm: float,
) -> None:
    """A cavity must leave the required 0.4 mm shell inside 10 mm backing."""

    with pytest.raises(ValidationError):
        FridgeMagnetItem(
            id="round-too-deep",
            shape="round",
            preset_key="custom",
            diameter_mm=12.0,
            thickness_mm=thickness_mm,
            center_x_mm=0.0,
            center_y_mm=0.0,
        )


@pytest.mark.parametrize(
    ("field_name", "field_value"),
    [
        ("diameter_mm", float("inf")),
        ("width_mm", float("inf")),
        ("height_mm", float("inf")),
        ("center_x_mm", float("inf")),
        ("center_y_mm", float("-inf")),
    ],
)
def test_fridge_magnet_item_rejects_non_finite_geometry(
    field_name: str,
    field_value: float,
) -> None:
    """Cavity geometry must stay finite before raster or vector processing."""

    payload = {
        "id": "magnet-non-finite",
        "shape": "round",
        "preset_key": "custom",
        "diameter_mm": 12.0,
        "thickness_mm": 3.0,
        "center_x_mm": 0.0,
        "center_y_mm": 0.0,
        field_name: field_value,
    }
    if field_name in {"width_mm", "height_mm"}:
        payload.update(
            {
                "shape": "rect",
                "diameter_mm": None,
                "width_mm": 15.0,
                "height_mm": 5.0,
                field_name: field_value,
            }
        )

    with pytest.raises(ValidationError):
        FridgeMagnetItem(**payload)


@pytest.mark.parametrize(
    ("thickness_mm", "expected_spacer_thick"),
    [(2.5, 2.96), (3.0, 3.44), (9.6, 10.0)],
)
def test_convert_generate_request_raises_backing_to_fit_fridge_cavity(
    thickness_mm: float,
    expected_spacer_thick: float,
) -> None:
    """Raster and vector generation receive one cavity-safe backing height."""

    request = ConvertGenerateRequest(
        lut_name="test-lut",
        spacer_thick=1.2,
        enable_fridge_magnet=True,
        fridge_magnets=[
            FridgeMagnetItem(
                id="round-1",
                shape="round",
                preset_key="custom",
                diameter_mm=12.0,
                thickness_mm=thickness_mm,
                center_x_mm=0.0,
                center_y_mm=0.0,
            ),
        ],
    )

    assert request.spacer_thick == expected_spacer_thick


def test_magnet_floor_uses_the_selected_material_layer_height() -> None:
    request = ConvertGenerateRequest.model_validate({
        "lut_name": "__material_archive__", "material_source": "material_archive", "spacer_thick": 0.4,
        "material_layer_height_mm": 0.04, "enable_fridge_magnet": True,
        "fridge_magnets": [{"id": "small", "preset_key": "custom", "shape": "rect", "width_mm": 6, "height_mm": 6,
                           "thickness_mm": 0.44, "center_x_mm": 1, "center_y_mm": 1}],
    })
    assert request.spacer_thick == pytest.approx(0.84)


def test_convert_generate_request_rejects_more_than_20_fridge_magnets() -> None:
    """API capacity matches the frontend and bug-report contract."""

    magnet = {
        "shape": "round",
        "preset_key": "custom",
        "diameter_mm": 12.0,
        "thickness_mm": 3.0,
        "center_x_mm": 0.0,
        "center_y_mm": 0.0,
    }
    with pytest.raises(ValidationError):
        ConvertGenerateRequest(
            lut_name="test-lut",
            enable_fridge_magnet=True,
            fridge_magnets=[
                {"id": f"round-{index}", **magnet}
                for index in range(21)
            ],
        )
