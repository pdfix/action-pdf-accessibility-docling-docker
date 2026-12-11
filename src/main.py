import argparse
import logging
import os
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from autotag import AutotagUsingDoclingLayoutRecognition
from constants import CONFIG_FILE, RENDER_DEFAULT, RENDER_HYBRID
from create_template import CreateTemplateJsonUsingDocling
from exceptions import (
    EC_ARG_GENERAL,
    MESSAGE_ARG_GENERAL,
    MESSAGE_ARG_OUTPUT_NOT_JSON,
    MESSAGE_ARG_OUTPUT_NOT_PDF,
    ArgumentBboxOverlapException,
    ArgumentInputNotPdfException,
    ArgumentOutputExtensionException,
    ArgumentOutputFolderNotExistsException,
    ArgumentParamsException,
    ExpectedException,
)
from image_update import DockerImageContainerUpdateChecker
from logger import get_logger
from params_parser import ParamsParser

logger: logging.Logger = get_logger()


def set_arguments(
    parser: argparse.ArgumentParser,
    names: list,
    required_output: bool = True,
    output_help: str = "",
    params_help: str = "",
) -> None:
    """
    Set arguments for the parser based on the provided names and options.

    Args:
        parser (argparse.ArgumentParser): The argument parser to set arguments for.
        names (list): List of argument names to set.
        required_output (bool): Whether the output argument is required. Defaults to True.
        output_help (str): Help shown for --output argument. Defaults to "".
        params_help (str): Help shown for --params argument. Defaults to "".
    """
    for name in names:
        match name:
            case "input":
                parser.add_argument("--input", "-i", type=str, required=True, help="The input PDF file.")
            case "key":
                parser.add_argument("--key", type=str, default="", nargs="?", help="PDFix license key.")
            case "name":
                parser.add_argument("--name", type=str, default="", nargs="?", help="PDFix license name.")
            case "password":
                parser.add_argument(
                    "--password", type=str, default="", help="Password to open a password-protected PDF document."
                )
            case "output":
                parser.add_argument("--output", "-o", type=str, required=required_output, help=output_help)
            case "params":
                parser.add_argument("--params", type=str, required=True, help=params_help)


def run_config_subcommand(args) -> None:
    get_pdfix_config(args.output)


def get_pdfix_config(path: str) -> None:
    """
    If Path is not provided, output content of config.
    If Path is provided, copy config to destination path.

    Args:
        path (string): Destination path for config.json file
    """
    config_path = os.path.join(Path(__file__).parent.absolute(), f"../{CONFIG_FILE}")

    with open(config_path, "r", encoding="utf-8") as file:
        if path is None:
            print(file.read())
        else:
            with open(path, "w") as out:
                out.write(file.read())


def check_output_file(output_path: str, extension: str, message: str) -> None:
    """
    Check the output file extension and that its folder exists before any processing.

    Args:
        output_path (str): Path to the output file.
        extension (str): Allowed lowercase extension, for example ".pdf".
        message (str): Error message when the extension is not allowed.
    """
    if Path(output_path).suffix.lower() != extension:
        raise ArgumentOutputExtensionException(message)
    output_folder: Path = Path(output_path).resolve().parent
    if not output_folder.is_dir():
        raise ArgumentOutputFolderNotExistsException(output_folder.as_posix())


def check_input_pdf(input_path: str) -> None:
    """
    Check that the input is an existing PDF file.

    Args:
        input_path (str): Path to the input PDF file.
    """
    path: Path = Path(input_path)
    if path.suffix.lower() != ".pdf" or not path.is_file():
        raise ArgumentInputNotPdfException(input_path)


def read_params(params_path: str) -> dict[str, Any]:
    """
    Read the params JSON file into a dictionary of param name and value.

    Args:
        params_path (str): Path to params JSON file.

    Returns:
        Param values by name.
    """
    params_parser = ParamsParser(params_path, [])
    params_parser.parse()
    return params_parser.params


def check_bool(params: dict[str, Any], name: str) -> bool:
    """
    On/off value from params.

    Args:
        params (dict[str, Any]): Params from the params JSON file.
        name (str): Param name, for example "chapters".

    Returns:
        Value of the param.
    """
    try:
        value: Any = params[name]
    except KeyError:
        raise ArgumentParamsException(f"Missing parameter '{name}'.")
    # PDFix Desktop writes JSON true/false; text is accepted for params written by hand
    if isinstance(value, bool):
        return value
    if str(value).lower() in ("yes", "true", "t", "1"):
        return True
    if str(value).lower() in ("no", "false", "f", "0"):
        return False
    raise ArgumentParamsException(f"Parameter '{name}' must be true or false, not '{value}'.")


def check_bbox_overlap(params: dict[str, Any]) -> float:
    """
    Bounding box overlap ratio from params.

    Args:
        params (dict[str, Any]): Params from the params JSON file.

    Returns:
        Overlap ratio from 0.0 to 1.0.
    """
    try:
        # PDFix Desktop writes the value as text ("0.6") or as number when the user changes it
        bbox_overlap: float = float(params["bbox_overlap"])
    except KeyError:
        raise ArgumentParamsException("Missing parameter 'bbox_overlap'.")
    except (TypeError, ValueError):
        raise ArgumentParamsException(f"Parameter 'bbox_overlap' must be a number, not '{params['bbox_overlap']}'.")
    if bbox_overlap < 0.0 or bbox_overlap > 1.0:
        raise ArgumentBboxOverlapException()
    return bbox_overlap


def check_render(params: dict[str, Any]) -> str:
    """
    How pages are rendered for layout recognition, from params.

    Args:
        params (dict[str, Any]): Params from the params JSON file.

    Returns:
        RENDER_DEFAULT or RENDER_HYBRID.
    """
    try:
        render: str = str(params["render"])
    except KeyError:
        raise ArgumentParamsException("Missing parameter 'render'.")
    if render not in (RENDER_DEFAULT, RENDER_HYBRID):
        allowed: str = f"{RENDER_DEFAULT} or {RENDER_HYBRID}"
        raise ArgumentParamsException(f"Parameter 'render' must be {allowed}, not '{render}'.")
    return render


# @KA:action pdfix_autotag_docling
# @KA:desc Tags a PDF document with the Docling (IBM) layout models: Docling recognizes headings with their levels,
# paragraphs, lists, tables, pictures, formulas, captions, footnotes, form fields and page headers and footers, and
# PDFix SDK tags the document from this layout in Docling reading order. The input file is not changed; the result is
# saved as the output file.
# @KA:context Use it to tag untagged PDFs or to replace bad tags; all existing tags and alternate texts are removed
# first. Runs locally in Docker and nothing leaves your computer; the first run downloads the image (about 8 GB) and
# takes longer. The image is built for Intel/AMD (amd64); on Apple silicon Docker emulates it, which is much slower.
# @KA:param input_pdf
# @KA:desc PDF document to process. It is only read, never changed. The license and the document are checked before
# Docling starts.
# @KA:problem "Input file must be an existing PDF document." (error 12)
# @KA:solution The file shown in the message was not found or does not have the `.pdf` extension. Select an existing PDF
# file.
# @KA:problem "Failed to open PDF document." and the next log line shows "PDFix SDK error 30" (error 24)
# @KA:solution The file is not a valid PDF. Open and save it again in a PDF editor and run the action again.
# @KA:problem "PDF document is password-protected. Remove the password with another action first." (error 30)
# @KA:solution The PDF needs a password to open. Remove the password with another action or in a PDF editor and run the
# action again. From the command line, pass the password with `--password`.
# @KA:problem "Docling failed to read the PDF document." (error 31)
# @KA:solution PDFix SDK opened the PDF but Docling cannot read it, mostly a damaged file. Open and save it again in a
# PDF editor and run the action again.
# @KA:param output_pdf
# @KA:desc Where the tagged PDF is saved, a file with the `.pdf` extension. The folder must already exist; an existing
# file with the same name is overwritten. Both are checked before the document is processed.
# @KA:problem "Output file must be PDF document." (error 13)
# @KA:solution Select an output file with the `.pdf` extension.
# @KA:problem "Output folder does not exist." (error 11)
# @KA:solution Create the folder shown in the message or select another output file.
# @KA:param process_formula
# @KA:desc When on, Docling recognizes every formula as LaTeX, which is attached to its `Formula` tag as MathML 3
# (associated file `mathml-3.xml`, like PDFix Desktop, with the annotation "Generated by Docling"). LaTeX is not used as
# alternate text. Off by default; it makes the action slower.
# @KA:problem A formula has no MathML, or the MathML does not match the formula.
# @KA:solution The formula model of Docling did not find the formula, or it misread it, mostly with complex or small
# formulas. This is a limit of the model Docling uses; write or correct the MathML manually, or try Set Formula MathML
# (Paddle) or (OpenAI).
# @KA:param describe_images
# @KA:desc When on, the SmolVLM model writes a short English description of every picture as alternate text of its
# `Figure` tag. Off by default; it makes the action much slower (minutes for a few pictures).
# @KA:problem Image descriptions are vague, start with "In this image we can see" or describe a chart badly.
# @KA:solution This is a limit of the small description model Docling uses. Check the alternate texts and correct them,
# or use Set Alternate Description (BLIP) or (OpenAI).
# @KA:param bbox_overlap
# @KA:desc How much, from 0.0 to 1.0, a piece of PDF content must overlap an area found by Docling to belong to it
# (default 0.6). Lower values put more content near the edge into the area, higher values less.
# @KA:problem "BBox overlap must be between 0.0 and 1.0." (error 14)
# @KA:solution Enter a value from 0.0 to 1.0, for example 0.6.
# @KA:param chapters
# @KA:desc When on (default), content is nested under its headings into chapters and sections (`Part` and `Sect` tags).
# Every page keeps its own copy of the chapter structure, so a chapter over three pages becomes three `Part` tags; the
# action Merge Chapters and Sections Split by Pages joins them. When off, the tags are grouped by pages.
# @KA:param render
# @KA:desc How pages are rendered for the layout model: `default` (docling-parse) recognizes tables better, `hybrid`
# (pypdfium for the images) recognizes lists better and avoids pages recognized as one big picture.
# @KA:problem A list is tagged as paragraphs, or a whole page became one Figure and its text is missing.
# @KA:solution Run the action again with **Render** `hybrid`.
# @KA:param sequential_headings
# @KA:desc When off (default), headings keep the levels from Docling, so a document may start with H2. When on, PDFix
# SDK tags a heading that skips a level (for example H3 after H1) as a paragraph.
# @KA:problem Headings are tagged as paragraphs.
# @KA:solution **Sequential Heading Levels** is on and the first heading was not tagged as a heading (for example a
# heading that is only an image). Turn it off and run the action again.
# @KA:logic Existing tags
# @KA:desc The action removes all tags, the structure tree and alternate texts of the input and tags the document again;
# nothing of the old tags is kept. Page headers and footers become artifacts.
# @KA:logic Parameters
# @KA:desc PDFix Desktop passes all settings of the action in one parameters file. Every setting must be there and have
# a valid value; they are checked before Docling starts.
# @KA:problem "Missing or invalid parameters." (error 15)
# @KA:solution The parameters from PDFix Desktop could not be read, a setting is missing or has a wrong value; the rest
# of the message says which. Check the settings of the action and run it again.
# @KA:logic Limits of the models
# @KA:desc Layout, OCR, tables, formulas and image descriptions come from the models Docling (IBM) uses. Typical
# mistakes: columns of multi-column or newspaper pages mixed, nested lists flattened, running page headers tagged as
# headings, a table of contents tagged as a table, pages that are only an image (no text layer) left untagged. Check the
# result and fix it with other actions or manually.
# @KA:problem A scanned PDF without text is not tagged.
# @KA:solution Docling reads the text with OCR, but PDFix SDK can tag only text that is in the PDF. Run an OCR action
# first (for example OCR (Tesseract)) and then this action.
# @KA:problem "Docling failed to process the PDF document." (error 32)
# @KA:solution Docling stopped with an error, the rest of the message says which. Often the computer has too little
# memory for a big document: give Docker more memory or split the PDF, and run the action again.
# @KA:logic PDFix license
# @KA:desc PDFix Desktop passes your PDFix license to the action automatically. Without a license the action runs in
# trial mode, which adds watermarks and may redact random content in the output PDF. The license is checked before
# Docling starts.
# @KA:problem The output PDF has watermarks or randomly redacted content.
# @KA:solution Trial mode is active. Activate your PDFix license in PDFix Desktop and run the action again.
# @KA:problem "Failed to authorize PDFix SDK account." and the next log line shows "PDFix SDK error 420" (error 22)
# @KA:solution The license name or key is not valid. Check the license in PDFix Desktop settings.
# @KA:problem "Failed to activate PDFix SDK account." and the next log line shows "PDFix SDK error 1205" (error 21)
# @KA:solution The license key is not valid. Check the license in PDFix Desktop settings.
def run_autotag_subcommand(args) -> None:
    # Check order as in other actions: output extension, output folder, input, values, then license
    check_output_file(args.output, ".pdf", MESSAGE_ARG_OUTPUT_NOT_PDF)
    check_input_pdf(args.input)
    params: dict[str, Any] = read_params(args.params)
    process_formula: bool = check_bool(params, "process_formula")
    describe_images: bool = check_bool(params, "describe_images")
    bbox_overlap: float = check_bbox_overlap(params)
    chapters: bool = check_bool(params, "chapters")
    render: str = check_render(params)
    sequential_headings: bool = check_bool(params, "sequential_headings")
    autotagging_pdf(
        args.name,
        args.key,
        args.input,
        args.output,
        args.password,
        process_formula,
        describe_images,
        bbox_overlap,
        chapters,
        render,
        sequential_headings,
    )


def autotagging_pdf(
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
    sequential_headings: bool,
) -> None:
    """
    Autotagging PDF document with provided arguments

    Args:
        license_name (Optional[str]): Name used in authorization in PDFix-SDK.
        license_key (Optional[str]): Key used in authorization in PDFix-SDK.
        input_path (str): Path to PDF document.
        output_path (str): Path to PDF document.
        password (str): Password of the PDF document, empty when it has none.
        do_formula_recognition (bool): Do also formula recognition.
        do_image_description (bool): Do also image description.
        bbox_overlap (float): How much bounding box from docling must overlap with PDF element area (0 = 0%, 1 = 100%).
        chapters (bool): Group content under headings into chapters and sections.
        render (str): How Docling renders page images for layout detection (RENDER_DEFAULT or RENDER_HYBRID).
        sequential_headings (bool): Keep headings in sequentially descending order.
    """
    autotag = AutotagUsingDoclingLayoutRecognition(
        license_name,
        license_key,
        input_path,
        output_path,
        password,
        do_formula_recognition,
        do_image_description,
        bbox_overlap,
        chapters,
        render,
        sequential_headings,
    )
    autotag.process_file()


# @KA:action pdfix_create_layout_template_json_docling
# @KA:desc Creates a PDFix layout template JSON with the Docling (IBM) layout models: the recognized headings,
# paragraphs, lists, tables, pictures, formulas and page headers and footers with their positions, in Docling reading
# order. The PDF is not changed.
# @KA:context Use it to check or edit the layout before tagging, and then tag the PDF with the template in PDFix
# Desktop. It runs without a PDFix license on purpose: trial mode does not change the template. Runs locally in Docker
# and nothing leaves your computer; the first run downloads the image (about 8 GB) and takes longer. The image is built
# for Intel/AMD (amd64); on Apple silicon Docker emulates it, which is much slower.
# @KA:param input_pdf
# @KA:desc PDF document to process. It is only read, never changed. The license and the document are checked before
# Docling starts.
# @KA:problem "Input file must be an existing PDF document." (error 12)
# @KA:solution The file shown in the message was not found or does not have the `.pdf` extension. Select an existing PDF
# file.
# @KA:problem "Failed to open PDF document." and the next log line shows "PDFix SDK error 30" (error 24)
# @KA:solution The file is not a valid PDF. Open and save it again in a PDF editor and run the action again.
# @KA:problem "PDF document is password-protected. Remove the password with another action first." (error 30)
# @KA:solution The PDF needs a password to open. Remove the password with another action or in a PDF editor and run the
# action again. From the command line, pass the password with `--password`.
# @KA:problem "Docling failed to read the PDF document." (error 31)
# @KA:solution PDFix SDK opened the PDF but Docling cannot read it, mostly a damaged file. Open and save it again in a
# PDF editor and run the action again.
# @KA:param output_json
# @KA:desc Where the layout template is saved, a file with the `.json` extension. The folder must already exist; an
# existing file with the same name is overwritten. Both are checked before the document is processed.
# @KA:problem "Output file must be JSON file." (error 13)
# @KA:solution Select an output file with the `.json` extension.
# @KA:problem "Output folder does not exist." (error 11)
# @KA:solution Create the folder shown in the message or select another output file.
# @KA:param process_formula
# @KA:desc When on, Docling recognizes every formula as LaTeX, which is converted to MathML; the template keeps it, but
# PDFix SDK does not use it from a template yet, so tag with AutoTag (Docling) to get MathML in Formula tags. Off by
# default; it makes the action slower.
# @KA:problem A formula has no MathML, or the MathML does not match the formula.
# @KA:solution The formula model of Docling did not find the formula, or it misread it, mostly with complex or small
# formulas. This is a limit of the model Docling uses; write or correct the MathML manually, or try Set Formula MathML
# (Paddle) or (OpenAI).
# @KA:param describe_images
# @KA:desc When on, the SmolVLM model writes a short English description of every picture as alternate text of its
# `Figure` tag. Off by default; it makes the action much slower (minutes for a few pictures).
# @KA:problem Image descriptions are vague, start with "In this image we can see" or describe a chart badly.
# @KA:solution This is a limit of the small description model Docling uses. Check the alternate texts and correct them,
# or use Set Alternate Description (BLIP) or (OpenAI).
# @KA:param bbox_overlap
# @KA:desc How much, from 0.0 to 1.0, a piece of PDF content must overlap an area found by Docling to belong to it
# (default 0.6). Lower values put more content near the edge into the area, higher values less.
# @KA:problem "BBox overlap must be between 0.0 and 1.0." (error 14)
# @KA:solution Enter a value from 0.0 to 1.0, for example 0.6.
# @KA:param chapters
# @KA:desc When on (default), content is nested under its headings into chapters and sections (`Part` and `Sect` tags).
# Every page keeps its own copy of the chapter structure, so a chapter over three pages becomes three `Part` tags; the
# action Merge Chapters and Sections Split by Pages joins them. When off, the tags are grouped by pages.
# @KA:param render
# @KA:desc How pages are rendered for the layout model: `default` (docling-parse) recognizes tables better, `hybrid`
# (pypdfium for the images) recognizes lists better and avoids pages recognized as one big picture.
# @KA:problem A list is tagged as paragraphs, or a whole page became one Figure and its text is missing.
# @KA:solution Run the action again with **Render** `hybrid`.
# @KA:logic Parameters
# @KA:desc PDFix Desktop passes all settings of the action in one parameters file. Every setting must be there and have
# a valid value; they are checked before Docling starts.
# @KA:problem "Missing or invalid parameters." (error 15)
# @KA:solution The parameters from PDFix Desktop could not be read, a setting is missing or has a wrong value; the rest
# of the message says which. Check the settings of the action and run it again.
# @KA:logic Limits of the models
# @KA:desc Layout, OCR, tables, formulas and image descriptions come from the models Docling (IBM) uses. Typical
# mistakes: columns of multi-column or newspaper pages mixed, nested lists flattened, running page headers tagged as
# headings, a table of contents tagged as a table, pages that are only an image (no text layer) left untagged. Check the
# result and fix it with other actions or manually.
# @KA:problem A scanned PDF without text is not tagged.
# @KA:solution Docling reads the text with OCR, but PDFix SDK can tag only text that is in the PDF. Run an OCR action
# first (for example OCR (Tesseract)) and then this action.
# @KA:problem "Docling failed to process the PDF document." (error 32)
# @KA:solution Docling stopped with an error, the rest of the message says which. Often the computer has too little
# memory for a big document: give Docker more memory or split the PDF, and run the action again.
def run_template_subcommand(args) -> None:
    # Check order as in other actions: output extension, output folder, input, values, then license
    check_output_file(args.output, ".json", MESSAGE_ARG_OUTPUT_NOT_JSON)
    check_input_pdf(args.input)
    params: dict[str, Any] = read_params(args.params)
    process_formula: bool = check_bool(params, "process_formula")
    describe_images: bool = check_bool(params, "describe_images")
    bbox_overlap: float = check_bbox_overlap(params)
    chapters: bool = check_bool(params, "chapters")
    render: str = check_render(params)
    create_template_json(
        args.name,
        args.key,
        args.input,
        args.output,
        args.password,
        process_formula,
        describe_images,
        bbox_overlap,
        chapters,
        render,
    )


def create_template_json(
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
    Creating template json for PDF document using provided arguments

    Args:
        license_name (Optional[str]): Name used in authorization in PDFix-SDK.
        license_key (Optional[str]): Key used in authorization in PDFix-SDK.
        input_path (str): Path to PDF document.
        output_path (str): Path to JSON file.
        password (str): Password of the PDF document, empty when it has none.
        do_formula_recognition (bool): Do also formula recognition.
        do_image_description (bool): Do also image description.
        bbox_overlap (float): How much bounding box from docling must overlap with PDF element area (0 = 0%, 1 = 100%).
        chapters (bool): Group content under headings into chapters and sections.
        render (str): How Docling renders page images for layout detection (RENDER_DEFAULT or RENDER_HYBRID).
    """
    template_creator = CreateTemplateJsonUsingDocling(
        license_name,
        license_key,
        input_path,
        output_path,
        password,
        do_formula_recognition,
        do_image_description,
        bbox_overlap,
        chapters,
        render,
    )
    template_creator.process_file()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Autotag PDF file using layout recognition",
    )

    subparsers = parser.add_subparsers(title="Commands", dest="command", required=True)

    # Config subparser
    config_subparser = subparsers.add_parser(
        "config",
        help="Extract config file for integration",
    )
    set_arguments(
        config_subparser,
        ["output"],
        False,
        "Output to save the config JSON file. Application output is used if not provided.",
    )
    config_subparser.set_defaults(func=run_config_subcommand)

    # Autotag subparser
    autotag_subparser = subparsers.add_parser(
        "tag",
        help="Run autotag PDF document",
    )
    set_arguments(
        autotag_subparser,
        [
            "name",
            "key",
            "input",
            "output",
            "password",
            "params",
        ],
        True,
        "The output PDF file.",
        "Path to JSON file with parameters process_formula, describe_images, bbox_overlap, chapters, render and"
        + " sequential_headings.",
    )
    autotag_subparser.set_defaults(func=run_autotag_subcommand)

    # Template subparser
    template_subparser = subparsers.add_parser(
        "template",
        help="Create layout template JSON.",
    )
    set_arguments(
        template_subparser,
        [
            "name",
            "key",
            "input",
            "output",
            "password",
            "params",
        ],
        True,
        "The output JSON file.",
        "Path to JSON file with parameters process_formula, describe_images, bbox_overlap, chapters and render.",
    )
    template_subparser.set_defaults(func=run_template_subcommand)

    # Parse arguments
    try:
        args = parser.parse_args()
    except ExpectedException as e:
        logger.error(e.message)
        sys.exit(e.error_code)
    except SystemExit as e:
        if e.code != 0:
            logger.error(MESSAGE_ARG_GENERAL)
            sys.exit(EC_ARG_GENERAL)
        # This happens when --help is used, exit gracefully
        sys.exit(0)
    except Exception as e:
        logger.error("Failed to run the program:")
        logger.exception(e)
        sys.exit(1)

    if hasattr(args, "func"):
        # Check for updates only when help is not checked
        update_checker = DockerImageContainerUpdateChecker()
        # Check it in separate thread not to be delayed when there is slow or no internet connection
        update_thread = threading.Thread(target=update_checker.check_for_image_updates)
        update_thread.start()

        # Measure the time it takes to process the input
        start_time: float = time.time()
        current_time: str = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        logger.info(f"Processing started at: {current_time}")

        # Run subcommand
        try:
            args.func(args)
        except ExpectedException as e:
            logger.error(e.message)
            if e.sdk_error:
                logger.error(e.sdk_error)
            sys.exit(e.error_code)
        except Exception as e:
            logger.error("Failed to run the program:")
            logger.exception(e)
            sys.exit(1)
        finally:
            elapsed_time: float = time.time() - start_time
            current_time = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
            logger.info(f"Processing finished at: {current_time}. Elapsed time: {elapsed_time:.2f} seconds")

            # Make sure to let update thread finish before exiting
            update_thread.join()
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
