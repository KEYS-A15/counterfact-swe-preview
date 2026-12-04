from pathlib import Path
from xml.etree import ElementTree

import pytest


ROOT = Path(__file__).parents[1]
SVG = "http://www.w3.org/2000/svg"


@pytest.mark.parametrize(
    ("filename", "view_box"),
    [
        ("counterfact-terminal.svg", "0 0 960 280"),
        ("evidence-panel.svg", "0 0 960 190"),
    ],
)
def test_readme_svg_has_accessible_name_and_stable_size(
    filename: str, view_box: str
) -> None:
    root = ElementTree.parse(ROOT / "assets" / filename).getroot()

    assert root.tag == f"{{{SVG}}}svg"
    assert root.attrib["viewBox"] == view_box
    assert root.attrib["role"] == "img"

    labelled_by = root.attrib["aria-labelledby"].split()
    child_ids = {child.attrib.get("id") for child in root}
    assert len(labelled_by) == 2
    assert set(labelled_by) <= child_ids

    title = root.find(f"{{{SVG}}}title")
    description = root.find(f"{{{SVG}}}desc")
    assert title is not None and title.text and title.text.strip()
    assert description is not None and description.text and description.text.strip()
