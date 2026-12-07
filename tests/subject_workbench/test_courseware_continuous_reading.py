from copy import deepcopy
from xml.etree import ElementTree as ET
import pytest

from deeptutor.subjects.courseware_preview import page_window
from deeptutor.services.parsing.mtef3_limits import EquationNativeParser
from document_equation_migration.equation3_mtef import Mtef3Parser
from tests.services.parsing.test_mtef3_limits import char, payload, template


def test_square_root_recovers_only_radicand_when_trailing_index_empty():
    stream = payload(template(13, 0, [template(13, 0, [char("t"), b""]), b""]))
    decoder = EquationNativeParser(stream)
    parsed = decoder.parse()
    nodes = ET.fromstring(parsed.mathml_text).findall(".//{*}msqrt")
    assert len(nodes) == 2 and all("".join(n.itertext()) == "t" for n in nodes)
    assert decoder.corrected_square_roots == 2 and parsed.parsed_bytes == len(stream)


@pytest.mark.parametrize(
    "version,variation,left,right",
    [(3, 1, "x", "n"), (2, 0, "t", ""), (3, 0, "", "t"), (3, 0, "a", "b")],
)
def test_unverified_radical_shapes_keep_original_decoder(version, variation, left, right):
    stream = payload(
        template(13, variation, [char(c, version) if c else b"" for c in (left, right)]), version
    )
    decoder = EquationNativeParser(stream)
    assert decoder.parse() == Mtef3Parser(stream).parse()
    assert decoder.corrected_square_roots == 0


def test_page_sequence_uses_one_source_without_rewriting_draft_or_hiding_gaps():
    proof = dict(
        source_sha256="a" * 64,
        page=1,
        slide_id="slide7",
        pdf_sha256="b" * 64,
        artifact_sha256="c" * 64,
    )
    candidate = dict(
        method="reference_reading",
        text="Given the initial conditions\n\n$$x(t)=a$$\n\nTherefore…",
        evidence=proof,
    )
    row = dict(
        page=1,
        slide_id="slide7",
        selected="human",
        text="My choice",
        issues=["formula_region_gap"],
        reading_regions=[{"kind": "image", "reason": "missing"}],
        candidates={
            "first": candidate,
            "other": {**candidate, "text": "distinct whole-page\n\nreading"},
        },
    )
    snap = dict(revision="current", source_sha256="a" * 64, pages=[row])
    before = deepcopy(snap)
    entry = page_window(snap, 0, False)["pages"][0]
    assert entry["continuous_readings"] == ["first", "other"]
    assert entry["selected"] == "human" and entry["text"] == "My choice" and snap == before
    for incorrect in [
        {"page": 2},
        {"slide_id": "wrong"},
        {"source_sha256": "bad"},
        {"artifact_sha256": None},
        {"bbox": [0, 0, 1, 1]},
    ]:
        row["candidates"]["first"] = {**candidate, "evidence": {**proof, **incorrect}}
        assert page_window(snap, 0, False)["pages"][0]["continuous_readings"] == ["other"]
