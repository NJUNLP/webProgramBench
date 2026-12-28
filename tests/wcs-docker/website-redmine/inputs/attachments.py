# /// script
# dependencies = ["python-docx>=1.2,<2", "Pillow>=11"]
# ///
"""Generate the attachment preview inputs in the test's output directory."""
from pathlib import Path
import shutil
import sys

from docx import Document
from PIL import Image, ImageDraw


def generate(folder: Path):
    folder.mkdir(exist_ok=True, parents=True)
    shutil.copyfile(Path(__file__).parent / "files/wcs-redmine.png", folder / "wcs-redmine.png")
    page = Image.new("RGB", (300, 200), "white")
    ImageDraw.Draw(page).text((30, 90), "WCS Redmine PDF preview", fill="black")
    page.save(folder / "wcs-redmine.pdf")
    document = Document()
    document.add_paragraph("WCS Redmine DOCX preview")
    document.save(folder / "wcs-redmine.docx")


if __name__ == "__main__":
    generate(Path(sys.argv[1]))
