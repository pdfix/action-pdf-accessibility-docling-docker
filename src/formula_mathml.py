"""
TEMPORARY: MathML for Formula tags is added after tagging, because the PDFix SDK layout template ignores the element
key "mathml" (JIRA ticket for PDFix SDK). Remove this module and its call in autotag.py when the layout template
attaches the MathML itself; the template already contains the key.
"""

import ctypes
import logging
from dataclasses import dataclass
from typing import Optional

from pdfixsdk import PdfDoc, PdfRect, PdsFileSpec, PdsObject, PdsStructElement, PdsStructTree, kPdsStructChildElement

from logger import get_logger

logger: logging.Logger = get_logger()

MATH_ML_VERSION: str = "mathml-3"  # latex2mathml creates MathML 3
MATH_ML_DESCRIPTION: str = "Presentation MathML alternative for Formula"
# Part of the smaller area that the Formula tag and the Docling formula must share to belong together
MIN_OVERLAP: float = 0.5


@dataclass
class FormulaMathml:
    """
    MathML of one Docling formula and where it is in the PDF.
    """

    page_number: int  # 1-based like Docling
    left: float
    bottom: float
    right: float
    top: float
    mathml: str


def add_formula_mathml(doc: PdfDoc, formulas: list[FormulaMathml]) -> None:
    """
    Attach MathML of Docling formulas to the Formula tags of a tagged document, like PDFix Desktop does. A tag gets the
    MathML of the formula on its page that overlaps it most.

    Args:
        doc (PdfDoc): Tagged document.
        formulas (list[FormulaMathml]): MathML of the formulas found by Docling.
    """
    struct_tree: Optional[PdsStructTree] = doc.GetStructTree()
    if struct_tree is None or len(formulas) == 0:
        return

    unused: list[FormulaMathml] = list(formulas)
    tags: list[PdsStructElement] = _find_formula_tags(struct_tree)
    added: int = 0
    for element in tags:
        page_index: int = element.GetPageNumber(0)
        if page_index < 0:
            continue
        formula: Optional[FormulaMathml] = _best_formula(element.GetBBox(page_index), page_index + 1, unused)
        if formula is None:
            logger.warning(f"No MathML for Formula tag on page {page_index + 1}")
            continue
        unused.remove(formula)
        if set_associated_file_math_ml(doc, element, formula.mathml):
            added += 1
    logger.info(f"MathML added to {added} of {len(tags)} Formula tags")


def _find_formula_tags(struct_tree: PdsStructTree) -> list[PdsStructElement]:
    """
    All Formula tags of the structure tree in tree order.

    Args:
        struct_tree (PdsStructTree): Structure tree of the document.

    Returns:
        Formula tags.
    """
    result: list[PdsStructElement] = []

    def walk(element: PdsStructElement) -> None:
        if element.GetType(True) == "Formula":
            result.append(element)
        for index in range(element.GetNumChildren()):
            if element.GetChildType(index) != kPdsStructChildElement:
                continue
            child_object: Optional[PdsObject] = element.GetChildObject(index)
            child: Optional[PdsStructElement] = (
                struct_tree.GetStructElementFromObject(child_object) if child_object else None
            )
            if child is not None:
                walk(child)

    for index in range(struct_tree.GetNumChildren()):
        child_object: Optional[PdsObject] = struct_tree.GetChildObject(index)
        root: Optional[PdsStructElement] = (
            struct_tree.GetStructElementFromObject(child_object) if child_object else None
        )
        if root is not None:
            walk(root)
    return result


def _best_formula(bbox: PdfRect, page_number: int, formulas: list[FormulaMathml]) -> Optional[FormulaMathml]:
    """
    Formula on the page that overlaps the tag most, at least MIN_OVERLAP of the smaller area.

    Args:
        bbox (PdfRect): Bounding box of the Formula tag.
        page_number (int): 1-based page of the tag.
        formulas (list[FormulaMathml]): Formulas not used yet.

    Returns:
        Best formula or None.
    """
    best: Optional[FormulaMathml] = None
    best_overlap: float = MIN_OVERLAP
    for formula in formulas:
        if formula.page_number != page_number:
            continue
        width: float = min(bbox.right, formula.right) - max(bbox.left, formula.left)
        height: float = min(bbox.top, formula.top) - max(bbox.bottom, formula.bottom)
        if width <= 0 or height <= 0:
            continue
        tag_area: float = (bbox.right - bbox.left) * (bbox.top - bbox.bottom)
        formula_area: float = (formula.right - formula.left) * (formula.top - formula.bottom)
        smaller: float = min(tag_area, formula_area)
        overlap: float = width * height / smaller if smaller > 0 else 0.0
        if overlap >= best_overlap:
            best, best_overlap = formula, overlap
    return best


def set_associated_file_math_ml(doc: PdfDoc, element: PdsStructElement, math_ml: str) -> bool:
    """
    Attach MathML as associated file (AF) to a structure element, like PDFix Desktop does (same as the Paddle action):
    file "mathml-3.xml", AFRelationship Supplement, embedded file of subtype application/mathml+xml, first AF.

    Args:
        doc (PdfDoc): Document of the element.
        element (PdsStructElement): Formula tag.
        math_ml (str): The MathML content.

    Returns:
        True when the associated file was added.
    """
    # Size in bytes, not characters
    data: bytearray = bytearray(math_ml.encode("utf-8"))
    raw_data: ctypes.Array[ctypes.c_ubyte] = (ctypes.c_ubyte * len(data)).from_buffer(data)
    file_spec: Optional[PdsFileSpec] = doc.CreateFileSpec(
        f"{MATH_ML_VERSION}.xml", MATH_ML_DESCRIPTION, "Supplement", "application/mathml+xml", raw_data, len(data)
    )
    if file_spec is None:
        logger.warning("Failed to create file specification for MathML")
        return False
    if not element.AddAssociatedFile(file_spec, 0):
        logger.warning("Failed to add MathML associated file to the Formula tag")
        return False
    return True
