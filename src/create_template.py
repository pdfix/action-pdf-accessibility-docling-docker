import json
from pathlib import Path
from typing import Optional

from pdfixsdk import Pdfix
from tqdm import tqdm

from ai import DoclingWrapper, InternalDocument
from constants import (
    PROGRESS_FIRST_STEP,
    PROGRESS_FOURTH_STEP,
    PROGRESS_SECOND_STEP,
    PROGRESS_THIRD_STEP,
)
from template_json import TemplateJsonCreator
from utils_sdk import initialize_sdk, open_document


class CreateTemplateJsonUsingDocling:
    """
    Class that takes care of creating layout template for PDFix SDK using Docling AI.
    """

    def __init__(
        self,
        license_name: Optional[str],
        license_key: Optional[str],
        input_path: str,
        output_path: str,
        password: str,
        do_formula_recognition: bool,
        do_image_description: bool,
        bbox_overlap: float,
        chapters: bool,
        render: str,
    ) -> None:
        """
        Initialize class for tagging pdf(s).

        Args:
            license_name (Optional[str]): Pdfix sdk license name (e-mail).
            license_key (Optional[str]): Pdfix sdk license key.
            input_path (str): Path to PDF document.
            password (str): Password of the PDF document, empty when it has none.
            output_path (str): Path where template JSON should be saved.
            do_formula_recognition (bool): Do also formula recognition.
            do_image_description (bool): Do also image description.
            bbox_overlap (float): How much bounding box from docling must overlap with PDF element area.
            chapters (bool): Group content under headings into chapters and sections.
            render (str): How Docling renders page images for layout detection.
        """
        self.license_name: Optional[str] = license_name
        self.license_key: Optional[str] = license_key
        self.input_path_str: str = input_path
        self.output_path_str: str = output_path
        self.password: str = password
        self.do_formula_recognition: bool = do_formula_recognition
        self.do_image_description: bool = do_image_description
        self.bbox_overlap: float = bbox_overlap
        self.chapters: bool = chapters
        self.render: str = render

    def process_file(self) -> None:
        """
        Automatically creates template json.
        """
        total_progress_count: int = (
            PROGRESS_FIRST_STEP + PROGRESS_SECOND_STEP + PROGRESS_THIRD_STEP + PROGRESS_FOURTH_STEP
        )
        with tqdm(total=total_progress_count) as progress_bar:
            progress_bar.set_description("Initializing")

            # License and document are checked before the long Docling run
            pdfix: Pdfix = initialize_sdk(self.license_name, self.license_key)
            open_document(pdfix, self.input_path_str, self.password).Close()

            wrapper: DoclingWrapper = DoclingWrapper(
                Path(self.input_path_str),
                self.password,
                self.do_formula_recognition,
                self.do_image_description,
                self.chapters,
                self.render,
                progress_bar,
                PROGRESS_SECOND_STEP,
            )

            progress_bar.update(PROGRESS_FIRST_STEP)
            progress_bar.set_description("Processing document")

            document: InternalDocument = wrapper.process_pdf()

            progress_bar.n = PROGRESS_FIRST_STEP + PROGRESS_SECOND_STEP
            progress_bar.set_description("Creating template")
            progress_bar.refresh()

            # Create template
            creator: TemplateJsonCreator = TemplateJsonCreator(
                self.input_path_str,
                self.password,
                self.bbox_overlap,
                self.chapters,
                progress_bar,
                PROGRESS_THIRD_STEP,
            )
            json_dict: dict = creator.process_document(document)

            progress_bar.n = PROGRESS_FIRST_STEP + PROGRESS_SECOND_STEP + PROGRESS_THIRD_STEP
            progress_bar.set_description("Saving template")
            progress_bar.refresh()

            # Save template to file
            with open(self.output_path_str, "w") as f:
                json.dump(json_dict, f, indent=2)

            progress_bar.n = total_progress_count
            progress_bar.set_description("Done")
            progress_bar.refresh()
