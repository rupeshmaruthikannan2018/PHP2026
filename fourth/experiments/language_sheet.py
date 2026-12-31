"""A sheet for native readers: English beside the translation. python experiments/language_sheet.py [folder]

Needs `pip install openpyxl`, which the program itself does not use.
"""

import json
import sys
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill

HERE = Path(__file__).resolve().parent.parent / "consenttrace"
HEAD = ["Where", "English", "Translation now", "Better wording (empty if fine)", "Remark"]


def leaves(tree, at=""):
    if isinstance(tree, dict):
        for key, value in tree.items():
            yield from leaves(value, f"{at}.{key}" if at else key)
    elif isinstance(tree, list):
        for i, value in enumerate(tree):
            yield from leaves(value, f"{at}.{i + 1}")
    else:
        yield at, tree


def lines(code):
    english, other = (json.loads((HERE / "texts" / f"{c}.json").read_text(encoding="utf-8")) for c in ("en", code))
    there = dict(leaves(other["notice"]))
    for at, text in leaves(english["notice"]):
        yield "Consent form: " + at, text, there[at]
    for name in ("health", "finance"):
        example = json.loads((HERE / "examples" / f"{name}.json").read_text(encoding="utf-8"))
        for part in ("purposeText", "useText", "fieldText"):
            there = dict(leaves(example[part][code], part))
            for at, text in leaves(example[part]["en"], part):
                yield f"Consent form, {name}: {at}", text, there[at]
    for key, text in english["words"].items():
        yield "Personal page", text, other["words"][key]


def main(folder="."):
    for code in ("hi", "ta"):
        book = Workbook()
        sheet = book.active
        sheet.title = {"hi": "Hindi", "ta": "Tamil"}[code]
        sheet.append(HEAD)
        for row in lines(code):
            sheet.append(row)
        for cell in sheet[1]:
            cell.font, cell.fill = Font(bold=True, color="FFFFFF"), PatternFill("solid", fgColor="0F766E")
        for column, width in zip("ABCDE", (28, 60, 60, 60, 30), strict=True):
            sheet.column_dimensions[column].width = width
        for row in sheet.iter_rows():
            for cell in row:
                cell.alignment = Alignment(wrap_text=True, vertical="top")
        sheet.freeze_panes = "A2"
        path = Path(folder) / f"language-check-{sheet.title.lower()}.xlsx"
        book.save(path)
        print(path, sheet.max_row - 1, "lines")


if __name__ == "__main__":
    main(*sys.argv[1:])
