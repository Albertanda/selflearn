"""DOC-R1 D1-02: lossless MinerU/Office block conversion and safe assets."""

from __future__ import annotations

import base64
import json
import os
from pathlib import Path

import pytest

from deeptutor.services.parsing.recognition_contracts import RecognitionContractError
from deeptutor.services.parsing.recognition_normalize import (
    legacy_text_for_block,
    normalize_blocks,
    table_text,
    text_projection,
)

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAusB9Y9Zk0sAAAAASUVORK5CYII="
)


def test_338_block_fixture_maps_every_block_and_keeps_list_text_once() -> None:
    blocks: list[dict] = []
    for index in range(298):
        blocks.append({"type": "text", "text": f"paragraph {index}", "page_idx": index % 73})
    for index in range(15):
        blocks.append(
            {
                "type": "list",
                "list_items": [f"item {index}-a", f"item {index}-b"],
                "page_idx": index % 73,
            }
        )
    for index in range(25):
        blocks.append(
            {
                "type": "image",
                "img_path": "images/pixel.png",
                "page_idx": index % 73,
            }
        )
    assert len(blocks) == 338

    result = normalize_blocks(
        blocks,
        seed="dprev_" + "a" * 32,
        default_unit="page",
        asset_root=None,
    )
    assert len(result.blocks) == 338
    assert [row["order"] for row in result.blocks] == list(range(338))
    assert all(len(row["source_block_ids"]) == 1 for row in result.blocks)
    assert len({row["block_id"] for row in result.blocks}) == 338

    projection = text_projection(result.blocks)
    joined = "\n".join(row["text"] for row in projection)
    assert joined.count("item 0-a") == 1
    assert "paragraph 297" in joined
    # Image-only blocks are preserved in the rich artifact but are not injected
    # into the legacy teaching-text projection as placeholder words.
    assert len(projection) >= 313


def test_list_table_chart_unknown_and_captions_are_all_explicit(tmp_path: Path) -> None:
    assets = tmp_path / "assets"
    assets.mkdir()
    (assets / "pixel.png").write_bytes(PNG)
    blocks = [
        {"type": "text", "text": "intro", "page_idx": 0},
        {
            "type": "list",
            "list_items": ["alpha", "beta"],
            "page_idx": 0,
        },
        {
            "type": "table",
            "table_body": (
                "<table><tr><td rowspan='2'>A</td><td>B</td></tr>"
                "<tr><td>C</td></tr></table>"
            ),
            "table_caption": ["Table 1"],
            "page_idx": 1,
        },
        {"type": "image", "img_path": "pixel.png", "page_idx": 2},
        {"type": "chart", "content": "", "page_idx": 3},
        {"type": "mystery", "text": "unknown but readable", "page_idx": 4},
    ]
    result = normalize_blocks(
        blocks,
        seed="dprev_" + "b" * 32,
        default_unit="page",
        asset_root=assets,
    )
    assert len(result.blocks) == len(blocks)
    kinds = [row["kind"] for row in result.blocks]
    assert kinds == ["text", "list", "table", "image", "chart", "unknown"]
    table = result.blocks[2]["text"]
    assert "<table" not in table
    assert "Table 1" in table
    assert "Table spans:" in table and "rowspan=2" in table and "colspan=1" in table
    assert result.blocks[1]["text"] == "- alpha\n- beta"
    assert "unknown_block" in {
        issue["code"] for issue in result.blocks[5]["issues"]
    }
    assert result.blocks[3]["asset_ids"]
    assert result.blocks[3]["issues"][0]["code"] == "unprocessed_visual"
    assert result.blocks[4]["issues"][0]["code"] == "unprocessed_visual"


def test_table_span_expansion_preserves_physical_grid_without_injecting_html() -> None:
    text, complete = table_text(
        "<table><tr><td colspan='2'>wide</td></tr>"
        "<tr><td>a</td><td>b</td></tr></table>"
    )
    assert complete is True
    assert "| wide |  |" in text
    assert "colspan=2" in text
    assert "<td" not in text


def test_path_traversal_absolute_escape_and_symlink_escape_are_rejected(
    tmp_path: Path,
) -> None:
    root = tmp_path / "assets"
    root.mkdir()
    outside = tmp_path / "secret.png"
    outside.write_bytes(PNG)
    (root / "link.png").symlink_to(outside)
    blocks = [
        {"type": "image", "img_path": "../secret.png", "page_idx": 0},
        {"type": "image", "img_path": str(outside), "page_idx": 1},
        {"type": "image", "img_path": "link.png", "page_idx": 2},
    ]
    result = normalize_blocks(
        blocks,
        seed="dprev_" + "c" * 32,
        default_unit="page",
        asset_root=root,
    )
    assert len(result.blocks) == 3
    assert all(not row["asset_ids"] for row in result.blocks)
    assert all(
        any(issue["code"] == "unsupported_asset" for issue in row["issues"])
        for row in result.blocks
    )
    public = json.dumps(result.public(), ensure_ascii=False)
    assert str(tmp_path) not in public
    assert "secret.png" not in public


def test_valid_asset_uses_opaque_content_id_and_no_public_path(tmp_path: Path) -> None:
    (tmp_path / "pixel.png").write_bytes(PNG)
    result = normalize_blocks(
        [{"type": "image", "img_path": "pixel.png", "page_idx": 0}],
        seed="dprev_" + "d" * 32,
        default_unit="page",
        asset_root=tmp_path,
    )
    asset_id = result.blocks[0]["asset_ids"][0]
    assert asset_id.startswith("asset_") and len(asset_id) > 20
    assert result.assets == [
        {
            "asset_id": asset_id,
            "sha256": asset_id.removeprefix("asset_"),
            "mime_type": "image/png",
            "bytes": len(PNG),
        }
    ]
    assert str(tmp_path) not in json.dumps(result.public())


def test_page_slide_mapping_and_bad_page_bbox_handling() -> None:
    result = normalize_blocks(
        [
            {"type": "text", "text": "pdf", "page_idx": 0, "bbox": [0, 0, 1, 1]},
            {"type": "text", "text": "ppt", "slide_idx": 2},
            {"type": "text", "text": "absolute bbox", "page_idx": 0, "bbox": [0, 0, 600, 800]},
        ],
        seed="dprev_" + "e" * 32,
        default_unit="page",
    )
    assert (result.blocks[0]["page"], result.blocks[0]["slide"]) == (1, None)
    assert result.blocks[0]["bbox"] == [0.0, 0.0, 1.0, 1.0]
    assert (result.blocks[1]["page"], result.blocks[1]["slide"]) == (None, 3)
    # Absolute pixel geometry has no safe 0..1 basis and must remain null.
    assert result.blocks[2]["bbox"] is None

    with pytest.raises(RecognitionContractError):
        normalize_blocks(
            [{"type": "text", "text": "bad", "page_idx": True}],
            seed="dprev_" + "f" * 32,
            default_unit="page",
        )


def test_legacy_projection_reads_lists_tables_and_formulas_without_html() -> None:
    cases = [
        ({"type": "list", "list_items": ["one", "two"]}, "- one\n- two"),
        (
            {"type": "table", "table_body": "<table><tr><td>x</td></tr></table>"},
            "| x |",
        ),
        ({"type": "equation", "text": r"$a^2+b^2=c^2$"}, r"$a^2+b^2=c^2$"),
        ({"type": "image", "img_path": "missing.png"}, ""),
        ({"type": "mystery", "text": "readable unknown"}, "readable unknown"),
    ]
    for block, expected in cases:
        text, _complete = legacy_text_for_block(block)
        assert expected in text
        assert "<table" not in text
