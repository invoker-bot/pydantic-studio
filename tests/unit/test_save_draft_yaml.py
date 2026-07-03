"""Tests for save_draft_yaml — partial-tree YAML writer."""

from __future__ import annotations

from typing import TYPE_CHECKING

from pydantic import BaseModel, Field

from pydantic_studio import build_form_tree
from pydantic_studio.variants import VariantRegistry, VariantSpec, build_variant_form_tree

if TYPE_CHECKING:
    from pathlib import Path


def test_save_draft_yaml_partial_tree(tmp_path: Path) -> None:
    """save_draft_yaml emits whatever to_python() returns; no validation."""
    from pydantic_studio.io.yaml_draft import save_draft_yaml

    class M(BaseModel):
        required_field: str
        optional_field: int = 42

    tree = build_form_tree(M)
    out = tmp_path / "draft.yaml"
    save_draft_yaml(tree, out)
    assert out.exists()


def test_save_draft_yaml_with_set_value(tmp_path: Path) -> None:
    from pydantic_studio.io.yaml_draft import save_draft_yaml

    class M(BaseModel):
        required_field: str
        optional_field: int = 42

    tree = build_form_tree(M)
    tree.set_value("optional_field", 99)
    out = tmp_path / "draft.yaml"
    save_draft_yaml(tree, out)
    content = out.read_text(encoding="utf-8")
    assert "99" in content


def test_save_draft_yaml_uses_aliases_without_validating_required_fields(
    tmp_path: Path,
) -> None:
    from pydantic_studio.io.yaml_draft import save_draft_yaml

    class AliasDraft(BaseModel):
        required_field: str
        api_key: str = Field(default="secret", alias="api-key")

    tree = build_form_tree(AliasDraft)
    result = tree.set_value("api_key", "rotated")
    assert result.ok is True

    out = tmp_path / "draft.yaml"
    save_draft_yaml(tree, out)

    content = out.read_text(encoding="utf-8")
    assert "api-key: rotated" in content
    assert "api_key" not in content


def test_save_draft_yaml_uses_aliases_inside_selected_union_branch(
    tmp_path: Path,
) -> None:
    from pydantic_studio.io.yaml_draft import save_draft_yaml

    class EmailDraft(BaseModel):
        address: str = "ops@example.com"

    class SlackDraft(BaseModel):
        api_key: str = Field(default="secret", alias="api-key")

    class UnionDraft(BaseModel):
        channel: EmailDraft | SlackDraft = Field(default_factory=SlackDraft)
        required_field: str

    tree = build_form_tree(UnionDraft)
    result = tree.set_value("channel.api_key", "rotated")
    assert result.ok is True

    out = tmp_path / "draft.yaml"
    save_draft_yaml(tree, out)

    content = out.read_text(encoding="utf-8")
    assert "api-key: rotated" in content
    assert "api_key" not in content


def test_save_draft_yaml_includes_inline_root_variant_discriminator(
    tmp_path: Path,
) -> None:
    from pydantic_studio.io.yaml_draft import save_draft_yaml

    class Email(BaseModel):
        address: str = "ops@example.com"

    class Slack(BaseModel):
        channel: str = "#ops"

    tree = build_variant_form_tree(
        VariantRegistry(
            [
                VariantSpec(id="email", model=Email),
                VariantSpec(id="slack", model=Slack),
            ]
        ),
        selected_id="slack",
        discriminator="class_name",
        persistence="inline_discriminator",
    )

    out = tmp_path / "draft.yaml"
    save_draft_yaml(tree, out)

    assert out.read_text(encoding="utf-8").splitlines()[0] == "class_name: slack"


def test_save_draft_yaml_atomic(tmp_path: Path) -> None:
    """Verify no .tmp- leftover after success."""
    from pydantic_studio.io.yaml_draft import save_draft_yaml
    from tests.fixtures.schemas import Server

    tree = build_form_tree(Server)
    out = tmp_path / "draft.yaml"
    save_draft_yaml(tree, out)
    leftovers = [p for p in tmp_path.iterdir() if p.name.startswith(".tmp-")]
    assert leftovers == []
