import json
import logging
from pathlib import Path

from docling.datamodel.backend_options import PdfBackendOptions
from docling.datamodel.base_models import ConversionStatus, InputFormat
from docling.datamodel.document import ConversionResult
from docling.datamodel.pipeline_options import PdfPipelineOptions
from docling.datamodel.settings import settings
from docling.document_converter import DocumentConverter, PdfFormatOption
from docling.exceptions import DocumentLoadError
from docling_core.types.doc import DoclingDocument
from pydantic import SecretStr
from tqdm import tqdm

from constants import PERCENT_AI, PERCENT_CONVERT, PERCENT_RENDER, RENDER_HYBRID
from docling_converter import DoclingConverter
from exceptions import DoclingFailedException, DoclingFailedToReadException
from hybrid_backend import HybridDocumentBackend
from internal_classes import InternalDocument
from logger import get_logger
from utils import disable_additional_logging

logger: logging.Logger = get_logger()


class DoclingWrapper:
    """
    Wrapper class for Docling processing.
    """

    def __init__(
        self,
        path: Path,
        password: str,
        do_formula_recognition: bool,
        do_image_description: bool,
        chapters: bool,
        render: str,
        progress_bar: tqdm,
        progress_units_total: int,
    ) -> None:
        """
        Constructor.

        Args:
            path (Path): Path to PDF document.
            password (str): Password of the PDF document, empty when it has none.
            do_formula_recognition (bool): If formulas are post-processed by Docling to create LaTeX representations.
            do_image_description (bool): If pictures are post-processed by Docling to create image descriptions.
            chapters (bool): Group content under headings into chapters and sections.
            render (str): How Docling renders page images for layout detection (RENDER_DEFAULT or RENDER_HYBRID).
            progress_bar (tqdm): Progress bar to update during processing.
            progress_units_total (int): Total number of units for progress bar for processing.
        """
        self.path: Path = path
        self.password: str = password
        self.do_formula_recognition: bool = do_formula_recognition
        self.do_image_description: bool = do_image_description
        self.chapters: bool = chapters
        self.render: str = render
        self.progress_bar: tqdm = progress_bar
        self.progress_units_total: int = progress_units_total

        # Disable unwanted log messages
        disable_additional_logging()

    def process_pdf(self) -> InternalDocument:
        """
        Process PDF document with Docling. The docling structure is converted into an internal representation so each
        item is on the correct page; some items are split between pages or across columns on the same page.

        Returns:
            Internal representation of PDF document with Docling Data.
        """
        docling_step_units: float = self.progress_units_total * (PERCENT_RENDER + PERCENT_AI)
        convert_step_units: float = self.progress_units_total * PERCENT_CONVERT

        # Run docling
        try:
            pipeline_options: PdfPipelineOptions = PdfPipelineOptions()
            pipeline_options.do_ocr = True
            pipeline_options.do_table_structure = True

            # Section header levels from PDF bookmarks, numbering and font style (style needs the parsed pages)
            pipeline_options.heading_hierarchy_options.enabled = True
            pipeline_options.generate_parsed_pages = True

            # Interactive form fields (AcroForm widgets) with their keys and hints, printed forms are not affected
            pipeline_options.extract_form_fields = True

            pipeline_options.do_formula_enrichment = self.do_formula_recognition
            pipeline_options.do_picture_description = self.do_image_description
            pipeline_options.artifacts_path = settings.cache_dir.joinpath("models")

            if self.do_image_description:
                # Overwrite default 0.05 value for 5% of the page area
                pipeline_options.picture_description_options.picture_area_threshold = 0.0

            # Password only when given, Docling opens a PDF without password otherwise
            backend_options: PdfBackendOptions = (
                PdfBackendOptions(password=SecretStr(self.password)) if self.password else PdfBackendOptions()
            )
            format_option: PdfFormatOption = PdfFormatOption(
                pipeline_options=pipeline_options, backend_options=backend_options
            )
            if self.render == RENDER_HYBRID:
                # Layout model detects lists better on page images rendered by pypdfium (tables are better with default)
                format_option = PdfFormatOption(
                    pipeline_options=pipeline_options, backend=HybridDocumentBackend, backend_options=backend_options
                )

            converter: DocumentConverter = DocumentConverter(format_options={InputFormat.PDF: format_option})
            result: ConversionResult = converter.convert(self.path)
        except DocumentLoadError as e:
            raise DoclingFailedToReadException(str(e))
        except Exception as e:
            # Docling reports other problems as ConversionError, models and libraries raise their own errors
            raise DoclingFailedException(f"{type(e).__name__}: {e}")

        if result.status != ConversionStatus.SUCCESS:
            # Partial success: some pages failed, the rest is tagged
            for error in result.errors:
                logger.warning(f"Docling: {error.error_message}")

        self.progress_bar.update(docling_step_units)

        # Convert Docling data into internal document
        internal_converter: DoclingConverter = DoclingConverter(
            result, self.chapters, self.path, self.progress_bar, convert_step_units
        )
        internal_document: InternalDocument = internal_converter.convert()
        document: DoclingDocument = result.document

        # Save Docling data about document into JSON file
        outputs_folder: Path = Path(__file__).parent.parent.joinpath("outputs")
        outputs_folder.mkdir(exist_ok=True)
        docling_json_path: Path = outputs_folder.joinpath(f"{self.path.stem}_output.json")

        with open(docling_json_path, "w") as f:
            json.dump(document.export_to_dict(), f, indent=4)

        # Return internal document
        return internal_document
