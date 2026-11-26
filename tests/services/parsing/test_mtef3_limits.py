"""Binary slot order for the Equation 3 templates supported by our adapter."""

from xml.etree import ElementTree as ET

import pytest

from deeptutor.services.parsing.mtef3_limits import EquationNativeParser
from document_equation_migration.equation3_mtef import Mtef3Parser


def char(value, version=3):
    return bytes([2, 130]) + ord(value).to_bytes(2 if version == 3 else 1, "little")


def template(kind, variation, elements):
    return bytes([3, kind, variation, 0]) + b"".join(
        b"\x01" + part + b"\x00" for part in elements
    ) + b"\x00"


def payload(encoded, version=3):
    return bytes([version, 1, 1, 3, 0]) + encoded + bytes([0])


@pytest.mark.parametrize(("selector", "variation", "symbol", "lo", "hi"), [
    (29, 1, "∑", "r", "s"),
    (21, 2, "∫", "9", "1"),
])
def test_double_limits_keep_wire_order(selector, variation, symbol, lo, hi):
    node = template(selector, variation, [char(c) for c in ("x", lo, hi, symbol)])
    stream = payload(node)
    parser = EquationNativeParser(stream)
    result = parser.parse()
    triple = ET.fromstring(result.mathml_text).find(".//{*}munderover")
    assert ["".join(child.itertext()) for child in triple] == [symbol, lo, hi]
    assert parser.corrected_limits == 1
    assert result.parsed_bytes == len(stream)


def test_v3_nested_operators_keep_separate_limits():
    sum_ = template(29, 1, [char(c) for c in ("x", "n", "m", "∑")])
    integral = template(21, 2, [sum_, char("b"), char("a"), char("∫")])
    parser = EquationNativeParser(payload(integral))
    root = ET.fromstring(parser.parse().mathml_text)
    assert [["".join(i.itertext()) for i in row] for row in root.findall(".//{*}munderover")] == [
        ["∫", "b", "a"], ["∑", "n", "m"]
    ]
    assert parser.corrected_limits == 2


@pytest.mark.parametrize(("version", "selector", "variation", "chars"), [
    (2, 29, 1, "xabS"), (3, 29, 0, "xn∑"), (3, 29, 2, "x∑"),
    (3, 31, 1, "xab∏"), (3, 29, 1, "xab?"),
])
def test_uncalibrated_versions_and_slot_shapes_match_pinned_decoder(version, selector, variation, chars):
    stream = payload(template(selector, variation, [char(c, version) for c in chars]), version)
    parser = EquationNativeParser(stream)
    assert parser.parse() == Mtef3Parser(stream).parse()
    assert parser.corrected_limits == 0
