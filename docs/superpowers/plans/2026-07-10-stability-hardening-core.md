# Core Stability Hardening Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Eliminate confirmed core data-loss, validation, extension-registry, TUI outcome, and atomic-write permission defects without changing valid user workflows.

**Architecture:** Keep `FormTree` authoritative and validate before snapshotting. Retain the active builder registry as runtime-only tree state, centralize atomic replacement in one stdlib-only helper, and make unrepresentable TOML fail before a temporary file is created.

**Tech Stack:** Python 3.11+, Pydantic v2, ruamel.yaml, tomlkit, Textual, pytest, Ruff, Pyright

## Global Constraints

- A rejected mutation must leave both tree values and `tree.snapshots` unchanged.
- Do not add a new wire-visible node kind when an existing node can express the invariant.
- Existing valid YAML, TOML, JSON, console, TUI, and Web behavior must remain compatible.
- New config and draft files remain mode `0600`; overwriting preserves existing permission bits.
- Run shell commands through `rtk` in this workspace.
- Commit each task separately with its tests; do not stage `.codex/config.toml`.

---

### Task 1: Reject lossy TOML nulls

**Files:**
- Modify: `tests/unit/test_toml_io.py`
- Modify: `src/pydantic_studio/io/toml.py`

**Interfaces:**
- Consumes: `save_toml(tree: FormTree, path: str | Path) -> None`
- Produces: path-specific `ValueError` for every TOML value that cannot reload equivalently

- [ ] **Step 1: Add sequence and presence-sensitive red tests**

Add these cases under `TestSaveToml`:

```python
def test_save_rejects_none_sequence_item_without_touching_target(
    self, tmp_path: Path
) -> None:
    from pydantic_studio.io.toml import save_toml

    class Config(BaseModel):
        values: list[int | None]

    out = tmp_path / "values.toml"
    out.write_text("original = true\n", encoding="utf-8")
    out.chmod(0o640)
    tree = build_form_tree(Config, existing={"values": [1, None, 2]})

    with pytest.raises(ValueError, match=r"explicit null at values\.1"):
        save_toml(tree, out)

    assert out.read_text(encoding="utf-8") == "original = true\n"
    assert stat.S_IMODE(out.stat().st_mode) == 0o640


def test_save_rejects_explicit_none_even_when_schema_default_is_none(
    self, tmp_path: Path
) -> None:
    from pydantic_studio.io.toml import save_toml

    class OptionalNone(BaseModel):
        value: int | None = None

    out = tmp_path / "explicit-none.toml"
    tree = build_form_tree(OptionalNone, existing={"value": None})

    with pytest.raises(ValueError, match="explicit null at value"):
        save_toml(tree, out)

    assert not out.exists()


def test_save_rejects_explicit_none_when_omission_changes_model_validator_output(
    self, tmp_path: Path
) -> None:
    from pydantic import model_validator
    from pydantic_studio.io.toml import save_toml

    class PresenceSensitive(BaseModel):
        value: int | None = None

        @model_validator(mode="before")
        @classmethod
        def distinguish_missing(cls, data):
            if isinstance(data, dict) and "value" not in data:
                return {**data, "value": 1}
            return data

    out = tmp_path / "presence.toml"
    tree = build_form_tree(PresenceSensitive, existing={"value": None})

    with pytest.raises(ValueError, match="explicit null at value"):
        save_toml(tree, out)

    assert not out.exists()
```

- [ ] **Step 2: Run the red tests**

Run:

```bash
rtk uv run pytest tests/unit/test_toml_io.py \
  -k 'none_sequence_item or schema_default_is_none or omission_changes_model_validator_output' -q
```

Expected: all three tests fail because the sequence element is removed or an
explicit null is omitted.

- [ ] **Step 3: Make TOML validation lossless**

In `src/pydantic_studio/io/toml.py`, first walk the node tree and reject every
node whose `emit_null` flag is true. The recursive walker handles `GroupNode`
using each child's serialization key from the group's `schema_class`,
`SequenceNode` using numeric indexes, `MappingNode` using each key node's
`to_python()` value, and `UnionNode` using its selected child. Check the current
node before descending so an explicitly-null container or union is rejected at
its own path. Call this walker from `save_toml` before building the tomlkit
document.

Then add the model-aware omission check:

```python
def _model_field_omission_reloads_as_none(
    data: dict[str, Any],
    schema: type[BaseModel],
    field_name: str,
    output_key: str,
) -> bool:
    candidate = dict(data)
    candidate.pop(output_key, None)
    try:
        restored = schema.model_validate(candidate, by_alias=True, by_name=True)
    except Exception:
        return False
    return getattr(restored, field_name) is None
```

In `_reject_unroundtrippable_toml_nulls`, handle non-explicit model-field `None`
values before
calling `_reject_unroundtrippable_toml_nulls_for_field_value`: use the helper
with the current model-level `data`, `schema`, `field_name`, and `output_key`, and
reject when omission does not restore `None`. Once a value is below a model-field
boundary, every `None` is unrepresentable. Replace the sequence traversal's
current `continue` with:

```python
if item is None:
    _raise_unrepresentable_toml_null(_toml_child_path(path, index))
```

Remove `if item is not None` from `_omit_toml_none_mapping_values`; that helper
must never silently change sequence length. Delete
`_field_omission_reloads_as_none`, because the model-aware helper supersedes it.

- [ ] **Step 4: Run focused and adjacent TOML tests**

Run:

```bash
rtk uv run pytest tests/unit/test_toml_io.py -q
```

Expected: all TOML tests pass, including ordinary optional fields whose omission reloads as `None`.

- [ ] **Step 5: Commit**

```bash
rtk git add src/pydantic_studio/io/toml.py tests/unit/test_toml_io.py
rtk git commit -m "fix(toml): reject lossy null serialization"
```

### Task 2: Retain the active builder registry

**Files:**
- Create: `tests/unit/test_custom_registry_lifetime.py`
- Modify: `src/pydantic_studio/tree/nodes.py`
- Modify: `src/pydantic_studio/tree/builder.py`
- Modify: `src/pydantic_studio/tree/draft.py`
- Modify: `src/pydantic_studio/tree/snapshots.py`
- Modify: `src/pydantic_studio/io/json_.py`
- Modify: `src/pydantic_studio/io/toml.py`
- Modify: `src/pydantic_studio/io/yaml.py`
- Modify: `src/pydantic_studio/io/dispatch.py`

**Interfaces:**
- Produces: `FormTree.bind_registry(registry: Registry) -> FormTree`
- Produces: `FormTree.registry -> Registry`
- Produces: optional keyword-only `registry: Registry | None = None` on config and draft load APIs

- [ ] **Step 1: Add a local-registry mutation red test**

Create these module-level fixtures. Module scope is required because
`StringNode.target_type_name` resolves the class by import path:

```python
class Token:
    def __init__(self, value: str) -> None:
        self.value = value

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Token) and other.value == self.value


class TokenList(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    values: list[Token] = Field(default_factory=list)


class TokenBuilder:
    def matches(self, type_: type) -> bool:
        return type_ is Token

    def build(self, type_: type, field_info: FieldInfo, existing: Any) -> StringNode:
        default = field_default(field_info)
        value = existing.value if isinstance(existing, Token) else existing
        return StringNode(
            name=field_info.alias or "<unnamed>",
            description=field_info.description,
            required=field_info.is_required(),
            value=value if value is not None else default,
            default=default,
            target_type_name=f"{Token.__module__}.{Token.__name__}",
        )


def _token_registry() -> Registry:
    registry = Registry()
    registry.register(StringBuilder())
    registry.register(TokenBuilder())
    registry.register(ListBuilder(registry))
    registry.register(GroupBuilder(registry))
    return registry
```

Import `FieldInfo` at runtime because `TokenBuilder.build` uses it in the
signature. Add:

```python
def test_custom_registry_survives_sequence_mutation() -> None:
    registry = _token_registry()
    tree = build_form_tree(TokenList, registry=registry)

    result = tree.add_item("values", Token("second"))

    assert result.ok, result.errors
    assert tree.to_instance().values == [Token("second")]


def test_failed_custom_registry_mutation_keeps_history_clean() -> None:
    registry = _token_registry()
    tree = build_form_tree(TokenList, registry=registry)
    before = tree.model_dump_json(context={ANY_SNAPSHOT_CONTEXT_KEY: True})

    result = tree.add_item("values", object())

    assert result.ok is False
    assert tree.snapshots == []
    assert tree.model_dump_json(context={ANY_SNAPSHOT_CONTEXT_KEY: True}) == before
```

- [ ] **Step 2: Run the mutation red tests**

```bash
rtk uv run pytest tests/unit/test_custom_registry_lifetime.py -q
```

Expected: the successful case returns `No NodeBuilder registered` because `add_item` uses `default_registry()`.

- [ ] **Step 3: Bind runtime-only registry state to FormTree**

Add `PrivateAttr`, a `TYPE_CHECKING` import for `Registry`, and the following
interface to `FormTree`:

```python
_registry: Registry | None = PrivateAttr(default=None)

@property
def registry(self) -> Registry:
    if self._registry is None:
        from pydantic_studio.tree.builder import default_registry

        self._registry = default_registry()
    return self._registry

def bind_registry(self, registry: Registry) -> FormTree:
    self._registry = registry
    return self
```

In `build_form_tree`, construct the tree and return `tree.bind_registry(reg)`.

- [ ] **Step 4: Thread registry through seed validation and mutations**

Give `_validate_seed_against_node`, `_validate_union_seed_against_node`,
`_build_seeded_node`, and `_reset_group_to_schema_defaults` a required
keyword-only `registry: Registry` parameter and propagate the same object on
every recursive call. Every `FormTree` mutation path passes `self.registry`.
Replace instance-method uses of `default_registry()` at sequence, mapping,
group, union, rename, insert, and root-variant call sites with `self.registry`.

- [ ] **Step 5: Add load and draft rebinding tests**

Add parameterized tests proving `load_json`, `load_toml`, `load_yaml`, `load_config`, `load_draft`, and `snapshots.draft_load` accept `registry=registry`, then successfully add a custom sequence item after loading.

Expected public signature pattern:

```python
def load_json(
    path: str | Path,
    schema: type[BaseModel],
    *,
    registry: Registry | None = None,
) -> FormTree:
    return build_form_tree(schema, existing=data, registry=registry)
```

For deserialized trees, call
`.bind_registry(registry if registry is not None else default_registry())`
after `model_validate_json`; do not use truthiness because an empty custom
registry is a valid caller-owned object.

- [ ] **Step 6: Run registry, container, union, I/O, and draft tests**

```bash
rtk uv run pytest \
  tests/unit/test_custom_registry_lifetime.py \
  tests/unit/test_sequence.py \
  tests/unit/test_mapping.py \
  tests/unit/test_union.py \
  tests/unit/test_json_io.py \
  tests/unit/test_toml_io.py \
  tests/unit/test_yaml_io.py \
  tests/unit/test_draft.py \
  tests/unit/test_snapshots.py -q
```

Expected: all pass; serialization contains no registry object.

- [ ] **Step 7: Type-check and commit**

```bash
rtk uv run ruff check
rtk uv run pyright src/pydantic_studio
rtk git add src/pydantic_studio tests/unit/test_custom_registry_lifetime.py
rtk git commit -m "fix(tree): retain custom registry during editing"
```

### Task 3: Support bare container annotations

**Files:**
- Modify: `tests/unit/test_sequence.py`
- Modify: `tests/unit/test_mapping.py`
- Modify: `src/pydantic_studio/types/sequences.py`
- Modify: `src/pydantic_studio/types/mapping.py`

**Interfaces:**
- Bare `list`/`set` items and bare `dict` keys/values are represented as `Any`

- [ ] **Step 1: Add bare-container red tests**

```python
@pytest.mark.parametrize(
    ("annotation", "existing", "expected"),
    [(list, [1, "two"], [1, "two"]), (set, {1, "two"}, {1, "two"})],
)
def test_bare_sequence_uses_any_items(annotation, existing, expected) -> None:
    Model = create_model("BareSequence", value=(annotation, annotation()))
    tree = build_form_tree(Model, existing={"value": existing})
    assert tree.to_instance().value == expected


def test_bare_dict_uses_any_keys_and_values() -> None:
    Model = create_model("BareMapping", value=(dict, {}))
    tree = build_form_tree(Model, existing={"value": {1: "one"}})
    assert tree.to_instance().value == {1: "one"}
```

- [ ] **Step 2: Run the red tests**

```bash
rtk uv run pytest tests/unit/test_sequence.py tests/unit/test_mapping.py -k bare -q
```

Expected: `NoBuilderError` for bare `list`, `set`, and `dict`.

- [ ] **Step 3: Match bare classes and default to Any**

```python
def matches(self, type_: type) -> bool:
    unwrapped = strip_annotated(type_)
    return unwrapped is list or get_origin(unwrapped) in {
        list,
        deque,
        Sequence,
        MutableSequence,
    }

# ListBuilder / SetBuilder
item_type = args[0] if args else Any

# DictBuilder
key_type = args[0] if len(args) >= 1 else Any
value_type = int if origin is Counter else args[1] if len(args) >= 2 else Any
```

For `SetBuilder.matches`, use `unwrapped is set or get_origin(unwrapped) in
{set, frozenset, Set, MutableSet}`. For `DictBuilder.matches`, use `unwrapped
is dict or get_origin(unwrapped) in {dict, Counter, OrderedDict, defaultdict,
Mapping, MutableMapping}`.

- [ ] **Step 4: Run focused and builder suites**

```bash
rtk uv run pytest tests/unit/test_sequence.py tests/unit/test_mapping.py tests/unit/test_builder.py -q
```

- [ ] **Step 5: Commit**

```bash
rtk git add src/pydantic_studio/types/sequences.py src/pydantic_studio/types/mapping.py \
  tests/unit/test_sequence.py tests/unit/test_mapping.py
rtk git commit -m "fix(types): support bare containers"
```

### Task 4: Enforce constant-null validation

**Files:**
- Modify: `tests/unit/test_optional_model_none_default.py`
- Modify: `tests/unit/test_sequence.py`
- Modify: `src/pydantic_studio/types/special.py`

**Interfaces:**
- `NoneBuilder` produces a single-choice `LiteralNode(choices=[None])`

- [ ] **Step 1: Add validate-first red tests**

```python
def test_none_only_annotation_rejects_non_none_without_mutating() -> None:
    class Host(BaseModel):
        marker: None = None

    tree = build_form_tree(Host)
    before = tree.to_python()
    marker = tree.root.find("marker")
    assert marker is not None
    assert marker.emit_null is False
    result = tree.set_value("marker", "not-null")

    assert result.ok is False
    assert tree.to_python() == before
    assert tree.snapshots == []
```

Add the equivalent `list[None]` item test to `test_sequence.py`.

- [ ] **Step 2: Confirm red**

```bash
rtk uv run pytest tests/unit/test_optional_model_none_default.py tests/unit/test_sequence.py \
  -k 'none_only or list_none' -q
```

Expected: the untouched schema default is incorrectly marked explicit, and
`set_value` returns success and records a snapshot.

- [ ] **Step 3: Reuse LiteralNode for the constant**

Change `NoneBuilder.build` to return:

```python
return LiteralNode(
    name=field_info.alias or "<unnamed>",
    description=field_info.description,
    required=field_info.is_required(),
    choices=[None],
    value=None,
    default=None,
    nullable=True,
)
```

Import `LiteralNode` locally to preserve the module's circular-import discipline.
Do not set `emit_null` in the builder: `GroupBuilder` marks caller-provided
`None` as explicit, while an untouched schema default must remain implicit.

- [ ] **Step 4: Run None, Literal, snapshot, and renderer tests**

```bash
rtk uv run pytest \
  tests/unit/test_optional_model_none_default.py \
  tests/unit/test_sequence.py \
  tests/unit/test_literal.py \
  tests/unit/test_snapshots.py \
  tests/unit/test_html_serialize.py -q
```

- [ ] **Step 5: Commit**

```bash
rtk git add src/pydantic_studio/types/special.py \
  tests/unit/test_optional_model_none_default.py tests/unit/test_sequence.py
rtk git commit -m "fix(types): enforce constant null values"
```

### Task 5: Reject foreign Enum members

**Files:**
- Modify: `tests/unit/test_enum.py`
- Modify: `src/pydantic_studio/tree/nodes.py`

**Interfaces:**
- `EnumNode.validate_value` accepts only members of its declared Enum class

- [ ] **Step 1: Add the red test**

```python
def test_enum_rejects_same_name_member_from_foreign_enum_without_mutating() -> None:
    class OtherColor(Enum):
        RED = "other-red"

    tree = build_form_tree(WithColor)
    before = tree.root.find("favorite").value

    result = tree.set_value("favorite", OtherColor.RED)

    assert result.ok is False
    assert tree.root.find("favorite").value is before
    assert tree.snapshots == []
```

- [ ] **Step 2: Confirm red**

```bash
rtk uv run pytest tests/unit/test_enum.py::test_enum_rejects_same_name_member_from_foreign_enum_without_mutating -q
```

Expected: result is currently successful because only `value.name` is checked.

- [ ] **Step 3: Validate the concrete Enum class**

```python
enum_cls = self._lookup_enum_class()
if enum_cls is not None and not isinstance(value, enum_cls):
    return (f"{value!r} is not a {short_name} member",)
if enum_cls is None:
    choice_classes = {type(member) for _, member in self.choices if isinstance(member, Enum)}
    if choice_classes and type(value) not in choice_classes:
        return (f"{value!r} is not a {short_name} member",)
```

Keep the name check for membership and keep snapshot rehydration unchanged.

- [ ] **Step 4: Run Enum and snapshot tests**

```bash
rtk uv run pytest tests/unit/test_enum.py tests/unit/test_snapshots.py -q
```

- [ ] **Step 5: Commit**

```bash
rtk git add src/pydantic_studio/tree/nodes.py tests/unit/test_enum.py
rtk git commit -m "fix(enum): reject foreign members"
```

### Task 6: Route CLI TUI through run_app

**Files:**
- Modify: `tests/unit/test_cli_edit.py`
- Modify: `src/pydantic_studio/cli.py`

**Interfaces:**
- CLI consumes `run_app(tree=tree, save_path=save_path) -> EditOutcome`, matching
  console and Web

- [ ] **Step 1: Rewrite the route test to expose the real boundary**

Patch `pydantic_studio.renderers.textual_.run_app`, not `StudioApp.run`:

```python
def test_edit_tui_cancelled_outcome_exits_without_failure_message(monkeypatch) -> None:
    from pydantic_studio.outcome import EditOutcome
    import pydantic_studio.renderers.textual_ as textual_module

    def fake_run_app(tree, save_path=None, readonly_paths=()):
        assert tree.root.find("port").value == 8080
        return EditOutcome("cancelled")

    monkeypatch.setattr(textual_module, "run_app", fake_run_app)
    result = runner.invoke(
        app,
        ["edit", "--frontend", "tui", "tests.fixtures.schemas:Server"],
    )
    assert result.exit_code == 1
    assert "edit failed" not in result.output.lower()
```

- [ ] **Step 2: Confirm the rewritten test is red**

```bash
rtk uv run pytest tests/unit/test_cli_edit.py -k tui -q
```

Expected: the patched `run_app` is not called because CLI instantiates `StudioApp` directly.

- [ ] **Step 3: Use the renderer function**

```python
elif frontend == "tui":
    from pydantic_studio.renderers.textual_ import run_app

    outcome = run_app(tree=tree, save_path=save_path)
```

- [ ] **Step 4: Run CLI and TUI outcome tests**

```bash
rtk uv run pytest tests/unit/test_cli_edit.py tests/unit/test_tui_v2_outcome.py -q
```

- [ ] **Step 5: Commit**

```bash
rtk git add src/pydantic_studio/cli.py tests/unit/test_cli_edit.py
rtk git commit -m "fix(cli): preserve TUI cancellation outcome"
```

### Task 7: Preserve file permissions during atomic writes

**Files:**
- Create: `src/pydantic_studio/_atomic.py`
- Create: `tests/unit/test_atomic_write.py`
- Modify: `src/pydantic_studio/io/json_.py`
- Modify: `src/pydantic_studio/io/toml.py`
- Modify: `src/pydantic_studio/io/yaml.py`
- Modify: `src/pydantic_studio/io/yaml_draft.py`
- Modify: `src/pydantic_studio/tree/draft.py`
- Modify: `src/pydantic_studio/tree/snapshots.py`
- Modify: `src/pydantic_studio/cli.py`

**Interfaces:**
- Produces: `atomic_open(path: Path, *, prefix: str, mode: Literal["w", "wb"], encoding: str | None = None)` context manager

- [ ] **Step 1: Add permission red tests**

```python
def test_atomic_open_preserves_existing_mode(tmp_path: Path) -> None:
    target = tmp_path / "config.json"
    target.write_text("old", encoding="utf-8")
    target.chmod(0o640)

    with atomic_open(target, prefix=".tmp-test-", mode="w", encoding="utf-8") as fh:
        fh.write("new")

    assert stat.S_IMODE(target.stat().st_mode) == 0o640


def test_atomic_open_uses_owner_only_mode_for_new_file(tmp_path: Path) -> None:
    target = tmp_path / "new.json"
    with atomic_open(target, prefix=".tmp-test-", mode="w", encoding="utf-8") as fh:
        fh.write("new")
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
```

Add one public-writer regression using `save_json` over an existing `0644` file.

- [ ] **Step 2: Confirm red**

```bash
rtk uv run pytest tests/unit/test_atomic_write.py tests/unit/test_json_io.py -k mode -q
```

Expected: helper import is missing and `save_json` changes `0644` to `0600`.

- [ ] **Step 3: Implement the stdlib-only helper**

```python
@contextmanager
def atomic_open(
    path: Path,
    *,
    prefix: str,
    mode: Literal["w", "wb"],
    encoding: str | None = None,
):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    existing_mode = stat.S_IMODE(path.stat().st_mode) if path.exists() else None
    fd, tmp = tempfile.mkstemp(prefix=prefix, dir=str(path.parent))
    try:
        if existing_mode is not None:
            os.chmod(tmp, existing_mode)
        kwargs = {} if "b" in mode else {"encoding": encoding or "utf-8"}
        with os.fdopen(fd, mode, **kwargs) as handle:
            yield handle
        os.replace(tmp, path)
    except Exception:
        Path(tmp).unlink(missing_ok=True)
        raise
```

- [ ] **Step 4: Migrate every atomic writer**

Replace each `mkstemp`/`fdopen`/`replace` block with `atomic_open`. Payload validation and serialization remain before entering the context. YAML passes its stream to `yaml.dump`; byte drafts use `mode="wb"`.

- [ ] **Step 5: Run all writer and CLI-fill tests**

```bash
rtk uv run pytest \
  tests/unit/test_atomic_write.py \
  tests/unit/test_json_io.py \
  tests/unit/test_toml_io.py \
  tests/unit/test_yaml_io.py \
  tests/unit/test_save_draft_yaml.py \
  tests/unit/test_draft.py \
  tests/unit/test_snapshots.py \
  tests/unit/test_cli.py -q
```

- [ ] **Step 6: Static checks and commit**

```bash
rtk uv run ruff check
rtk uv run pyright src/pydantic_studio
rtk git add src/pydantic_studio tests/unit/test_atomic_write.py
rtk git commit -m "fix(io): preserve modes on atomic replace"
```

### Task 8: Verify the core workstream

**Files:**
- Modify only if verification exposes a regression in files already changed by Tasks 1–7

- [ ] **Step 1: Run the default suite**

```bash
rtk uv run pytest -q
```

Expected: all default tests pass.

- [ ] **Step 2: Run static and docs gates**

```bash
rtk uv run ruff check
rtk uv run pyright src/pydantic_studio
rtk uv run mkdocs build --strict
rtk proxy git diff --check
```

Expected: every command exits zero.

- [ ] **Step 3: Record the verified boundary**

Do not create a verification-only commit. Confirm the worktree contains only the intentionally untracked `.codex/config.toml` before moving to the Web plan.
