"""Convert XML or Excel (.xls, .xlsx) files to CSV."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path

import pandas as pd

EXCEL_EXTENSIONS = {".xls", ".xlsx"}
XML_EXTENSIONS = {".xml"}
TO_CSV_EXTENSIONS = EXCEL_EXTENSIONS | XML_EXTENSIONS


def _xml_flat_rows(root: ET.Element, row_tag: str | None) -> list[dict[str, str]]:
    """Turn XML into rows of dicts by repeating child elements.
    If row_tag is None, use the first repeated child tag name.
    """
    if row_tag is None:
        children = list(root)
        if not children:
            return []
        # Use tag that repeats
        counts: dict[str, int] = {}
        for c in children:
            counts[c.tag] = counts.get(c.tag, 0) + 1
        row_tag = max(counts, key=counts.get) if counts else children[0].tag

    rows: list[dict[str, str]] = []
    for elem in root.findall(f".//{row_tag}"):
        row: dict[str, str] = {}
        for child in elem:
            text = (child.text or "").strip()
            row[child.tag] = text
        if row:
            rows.append(row)
    return rows


def xml_to_csv(
    xml_path: Path | str,
    csv_path: Path | str | None = None,
    *,
    row_tag: str | None = None,
    encoding: str = "utf-8",
) -> Path:
    """Convert an XML file to CSV.

    Tries pandas.read_xml first (good for tabular XML). If that fails or
    the XML has a simple repeating structure, falls back to a flat row parser.

    Args:
        xml_path: Path to the .xml file.
        csv_path: Path for the output .csv. If None, uses xml_path with .csv suffix.
        row_tag: Optional tag name that wraps each row (e.g. "record", "row").
                 If None, the first repeated child tag under the root is used.
        encoding: Encoding for reading the XML file.

    Returns:
        Path to the written CSV file.
    """
    xml_path = Path(xml_path)
    if not xml_path.exists():
        raise FileNotFoundError(f"XML file not found: {xml_path}")
    if csv_path is None:
        csv_path = xml_path.with_suffix(".csv")
    csv_path = Path(csv_path)

    df: pd.DataFrame | None = None

    # Try pandas read_xml (pandas >= 1.3)
    try:
        with xml_path.open(encoding=encoding) as f:
            df = pd.read_xml(f)
    except Exception:
        df = None

    if df is None or df.empty:
        with xml_path.open(encoding=encoding) as f:
            tree = ET.parse(f, parser=ET.XMLParser(encoding=encoding))
        root = tree.getroot()
        rows = _xml_flat_rows(root, row_tag)
        if not rows:
            raise ValueError(
                f"No tabular data found in {xml_path}. "
                "Try specifying row_tag= for the element that wraps each row."
            )
        df = pd.DataFrame(rows)

    df.to_csv(csv_path, index=False, encoding="utf-8")
    return csv_path


def xls_to_csv(
    xls_path: Path | str,
    csv_path: Path | str | None = None,
    *,
    sheet_name: str | int = 0,
) -> Path:
    """Convert an Excel (.xls or .xlsx) file to CSV.

    Args:
        xls_path: Path to the .xls or .xlsx file.
        csv_path: Path for the output .csv. If None, uses xls_path with .csv suffix.
        sheet_name: Sheet to read (0-indexed or name). Default is first sheet.

    Returns:
        Path to the written CSV file.
    """
    xls_path = Path(xls_path)
    if not xls_path.exists():
        raise FileNotFoundError(f"Excel file not found: {xls_path}")
    if csv_path is None:
        csv_path = xls_path.with_suffix(".csv")
    csv_path = Path(csv_path)

    df = pd.read_excel(xls_path, sheet_name=sheet_name, dtype=str)
    df.to_csv(csv_path, index=False, encoding="utf-8")
    return csv_path


def to_csv(
    input_path: Path | str,
    csv_path: Path | str | None = None,
    *,
    row_tag: str | None = None,
    sheet_name: str | int = 0,
    encoding: str = "utf-8",
) -> Path:
    """Convert XML or Excel (.xls, .xlsx) to CSV. Dispatches by file extension."""
    input_path = Path(input_path)
    suffix = input_path.suffix.lower()
    if suffix not in TO_CSV_EXTENSIONS:
        raise ValueError(
            f"Unsupported format: {suffix}. Use one of {sorted(TO_CSV_EXTENSIONS)}"
        )
    if suffix in EXCEL_EXTENSIONS:
        return xls_to_csv(input_path, csv_path, sheet_name=sheet_name)
    return xml_to_csv(input_path, csv_path, row_tag=row_tag, encoding=encoding)
