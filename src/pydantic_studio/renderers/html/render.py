"""Server-side preview helpers for the React-backed web renderer."""

from __future__ import annotations

import io
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, cast

if TYPE_CHECKING:
    from pydantic_studio.tree.nodes import FormTree


def render_yaml_preview(tree: FormTree) -> str:
    """Render the FormTree as YAML for preview display.

    Tries ``to_output_python`` first (the validated canonical form). Falls
    back to draft output if validation hasn't passed. Either source is then coerced through
    ``_coerce_to_yaml_safe`` so ruamel.yaml — which can't
    natively represent Enum/Decimal/UUID/time/timedelta — gets a safe
    payload. Any remaining failure returns ``<preview error: …>``
    instead of propagating; the preview must always return a string.
    """
    from pydantic_studio.exceptions import ValidationFailedError
    from pydantic_studio.io.yaml import _build_commented_map, _yaml

    schema = tree.schema_class
    if schema is None:
        return "<no schema>"
    try:
        data = tree.to_output_python(by_alias=True, mask_plain_secrets=True)
    except ValidationFailedError:
        try:
            data = _preview_draft_output(tree)
        except Exception as e:
            return f"<preview error: {e}>"
    except Exception as e:
        return f"<preview error: {e}>"
    is_root_model = bool(getattr(schema, "__pydantic_root_model__", False))
    if data is None or (not is_root_model and not data):
        return "<empty>"
    try:
        safe = _coerce_to_yaml_safe(data)
        buf = io.StringIO()
        if is_root_model and not isinstance(safe, Mapping):
            _yaml().dump(safe, buf)
        else:
            cm = _build_commented_map(cast("dict[str, Any]", safe), schema, source=None)
            _yaml().dump(cm, buf)
        return buf.getvalue()
    except Exception as e:
        return f"<preview error: {e}>"


def _preview_draft_output(tree: FormTree) -> Any:
    from pydantic_studio.io.yaml_draft import _draft_output_python
    from pydantic_studio.tree.nodes import _overlay_plain_secret_output_values

    data = _draft_output_python(tree)
    return _overlay_plain_secret_output_values(
        data,
        tree.root,
        by_alias=True,
        mask=True,
    )


def _coerce_to_yaml_safe(obj: Any) -> Any:
    """Recursively convert Python objects to YAML-representable forms.

    ruamel.yaml natively handles str/int/float/bool/None/list/dict/
    date/datetime. Bytes are rendered as hex to match persisted config
    output instead of YAML's ``!!binary`` representation. Everything else
    (Enum incl. StrEnum/IntEnum,
    Decimal, UUID, time, timedelta, Path, HttpUrl, IPvXAddress, etc.)
    raises ``RepresenterError`` — pre-flatten with ``str()`` here so the
    preview survives. The legacy renderer skipped this step and crashed
    silently whenever any of those types reached the dumper via the
    ``tree.to_python()`` fallback path.

    SecretStr / SecretBytes are masked rather than revealed so users
    don't accidentally screenshot a preview with plaintext secrets.
    """
    from datetime import date, datetime
    from enum import Enum

    if isinstance(obj, dict):
        return _coerce_mapping_to_yaml_safe(obj)
    if isinstance(obj, (list, tuple)):
        return [_coerce_to_yaml_safe(v) for v in obj]
    if hasattr(obj, "get_secret_value"):
        return "**********"
    if isinstance(obj, Enum):
        # StrEnum.value / IntEnum.value are plain str/int (not the enum
        # itself), so this unwraps cleanly. Otherwise fall to str(member).
        return obj.value if isinstance(obj.value, (str, int, float, bool)) else str(obj)
    if isinstance(obj, (bytes, bytearray)):
        return bytes(obj).hex()
    if obj is None or isinstance(obj, (str, int, float, bool, date, datetime)):
        return obj
    return str(obj)


def _coerce_mapping_to_yaml_safe(value: dict[Any, Any]) -> dict[Any, Any]:
    reserved_non_secret_output_keys: set[str] = set()
    reserved_non_secret_yaml_keys: set[Any] = set()
    for raw_key in value:
        if hasattr(raw_key, "get_secret_value"):
            continue
        output_key = _coerce_mapping_key_to_output_safe(raw_key)
        if output_key in reserved_non_secret_output_keys:
            msg = f"duplicate YAML key {output_key!r} after preview key normalization"
            raise ValueError(msg)
        reserved_non_secret_output_keys.add(output_key)
        reserved_non_secret_yaml_keys.add(_coerce_mapping_key_to_yaml_safe(raw_key))

    out: dict[Any, Any] = {}
    seen_output_keys: set[str] = set()
    masked_secret_index = 0
    for raw_key, raw_value in value.items():
        if hasattr(raw_key, "get_secret_value"):
            while True:
                key = _masked_secret_mapping_key(masked_secret_index)
                masked_secret_index += 1
                if key not in reserved_non_secret_yaml_keys and key not in out:
                    break
        else:
            output_key = _coerce_mapping_key_to_output_safe(raw_key)
            if output_key in seen_output_keys:
                msg = f"duplicate YAML key {output_key!r} after preview key normalization"
                raise ValueError(msg)
            seen_output_keys.add(output_key)
            key = _coerce_mapping_key_to_yaml_safe(raw_key)
        if key in out:
            msg = f"duplicate YAML key {key!r} after preview key normalization"
            raise ValueError(msg)
        out[key] = _coerce_to_yaml_safe(raw_value)
    return out


def _coerce_mapping_key_to_yaml_safe(key: Any) -> Any:
    from datetime import date, datetime

    safe_key = _coerce_to_yaml_safe(key)
    if safe_key is None or isinstance(
        safe_key,
        (str, int, float, bool, date, datetime),
    ):
        return safe_key
    return str(safe_key)


def _coerce_mapping_key_to_output_safe(key: Any) -> str:
    from pydantic_studio.tree.nodes import _json_safe_any_key

    return _json_safe_any_key(key)


def _masked_secret_mapping_key(index: int) -> str:
    return "**********" if index == 0 else f"**********#{index + 1}"
