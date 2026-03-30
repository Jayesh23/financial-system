from __future__ import annotations

import csv
import hashlib
import json
import re
import shutil
import time
import uuid
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path

import pandas as pd
from dateutil import parser

try:
    from rapidfuzz import fuzz, process
except ImportError:  # pragma: no cover - exercised only when optional dep is missing
    from difflib import SequenceMatcher

    class _FallbackFuzz:
        @staticmethod
        def partial_ratio(left: str, right: str) -> float:
            return SequenceMatcher(None, left, right).ratio() * 100

    class _FallbackProcess:
        @staticmethod
        def extractOne(query: str, choices: list[str], scorer):
            best_choice = None
            best_score = -1.0
            for choice in choices:
                score = scorer(query, choice)
                if score > best_score:
                    best_choice = choice
                    best_score = score
            if best_choice is None:
                return None
            return best_choice, best_score, None

    fuzz = _FallbackFuzz()
    process = _FallbackProcess()

from finance_tracer.db import get_base_dir, get_connection


SUPPORTED_EXTENSIONS = {".csv", ".xls", ".xlsx"}

# Descriptions containing any of these (case-insensitive) are dropped after parse.
EXCLUDED_DESCRIPTION_SUBSTRINGS: tuple[str, ...] = (
    "AUTOPAY THANK YOU",
    "CREDIT CARD PAYMENT",
)

_TRANSFER_HINT = re.compile(
    r"\b(INTERNAL\s+TRANSFER|FUND\s+TRANSFER|OWN\s+ACCOUNT|"
    r"TRANSFER\s+TO\s+.*\s+(SAV|CURRENT)|NEFT.*SELF|IMPS.*SELF)\b",
    re.I,
)


@dataclass(frozen=True)
class Paths:
    base: Path
    incoming: Path
    banks: Path
    archive: Path
    normalized: Path
    config: Path
    manual_csv: Path


def get_paths() -> Paths:
    base = get_base_dir()
    paths = Paths(
        base=base,
        incoming=base / "incoming",
        banks=base / "Banks",
        archive=base / "archive",
        normalized=base / "normalized",
        config=base / "bank-config.json",
        manual_csv=base / "manual_mappings.csv",
    )
    for folder in (paths.incoming, paths.archive, paths.normalized):
        folder.mkdir(parents=True, exist_ok=True)
    return paths


def load_bank_config(paths: Paths) -> dict:
    if paths.config.exists():
        return json.loads(paths.config.read_text(encoding="utf-8"))
    return {"banks": {"generic": {"mappings": {}}}}


def sha1_hash(value: str) -> str:
    return hashlib.sha1(value.encode("utf-8")).hexdigest()


def sha1_file(path: Path) -> str:
    return hashlib.sha1(path.read_bytes()).hexdigest()


def logical_stem_from_upload(path: Path) -> str:
    """Strip `upload_<timestamp>_` prefix so the same user filename maps to one logical stem."""
    stem = path.stem
    if stem.startswith("upload_"):
        body = stem[7:]
        idx = body.find("_")
        if idx != -1 and body[:idx].isdigit():
            tail = body[idx + 1 :]
            if tail:
                stem = tail
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", stem).strip("._-") or "statement"
    return safe[:100]


def synthetic_account_fingerprint_key(meta: dict[str, str | None]) -> str:
    """Stable account facet for local/CSV mode (matches ensure_account semantics, no UUID)."""
    return "syn|{}|{}|{}".format(
        meta.get("bank") or "",
        meta.get("account_type") or "",
        (meta.get("mask_last4") or "").strip(),
    )


def mask_from_filename(name: str) -> str | None:
    nums = re.findall(r"\d{4,}", name)
    if not nums:
        return None
    last = nums[-1]
    return last[-4:] if len(last) >= 4 else last


def resolve_account_metadata(path: Path, bank: str, config: dict) -> dict[str, str | None]:
    bank_cfg = config.get("banks", {}).get(bank, {})
    path_upper = str(path.resolve()).upper()
    name_upper = path.name.upper()
    default_type = str(bank_cfg.get("default_account_type", "savings") or "savings")
    account_type = default_type
    label_suffix = "Credit Card" if default_type == "credit_card" else "Savings"

    matched = False
    for seg in bank_cfg.get("path_segments") or []:
        sub = str(seg.get("substring", "")).upper()
        if sub and sub in path_upper:
            account_type = str(seg.get("account_type", account_type) or account_type)
            label_suffix = str(seg.get("label", label_suffix) or label_suffix)
            matched = True
            break
    if not matched:
        for seg in bank_cfg.get("filename_segments") or []:
            sub = str(seg.get("substring", "")).upper()
            if sub and sub in name_upper:
                account_type = str(seg.get("account_type", account_type) or account_type)
                label_suffix = str(seg.get("label", label_suffix) or label_suffix)
                break

    if account_type not in ("savings", "credit_card", "other"):
        account_type = "other"
    mask = mask_from_filename(path.name)
    bank_label = bank if bank and bank != "generic" else "Generic"
    label = f"{bank_label} · {label_suffix}"
    if mask:
        label = f"{label} · …{mask}"
    return {
        "bank": bank_label,
        "account_type": account_type,
        "mask_last4": mask,
        "label": label,
    }


def infer_txn_type(description: str, amount: Decimal) -> str:
    raw = str(description or "")
    upper = raw.upper()
    if _TRANSFER_HINT.search(upper):
        return "transfer"
    if amount > 0:
        return "income"
    if amount < 0:
        return "expense"
    return "expense"


def ensure_account(
    conn,
    *,
    bank: str,
    account_type: str,
    mask_last4: str | None,
    label: str,
) -> str:
    at = account_type if account_type in ("savings", "credit_card", "other") else "other"
    mask = (mask_last4 or "").strip() or None
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT id FROM accounts
            WHERE bank = %s AND account_type = %s
              AND COALESCE(mask_last4, '') = COALESCE(%s, '')
            """,
            (bank, at, mask),
        )
        found = cur.fetchone()
        if found:
            return str(found[0])
        cur.execute(
            """
            INSERT INTO accounts (bank, account_type, label, mask_last4)
            VALUES (%s, %s, %s, %s)
            RETURNING id
            """,
            (bank, at, label, mask),
        )
        row = cur.fetchone()
        if not row:
            raise RuntimeError("failed to create account")
        return str(row[0])


def normalize_description(desc: object) -> str:
    if pd.isna(desc):
        return ""
    normalized = re.sub(r"[^A-Z0-9\s]", " ", str(desc).upper())
    return re.sub(r"\s+", " ", normalized).strip()


def _norm_bank_match_text(value: str) -> str:
    return re.sub(r"[^A-Z0-9]+", " ", value.upper()).strip()


def detect_bank_from_filename(filename: str, config: dict) -> str:
    normalized_name = _norm_bank_match_text(filename)
    for bank_name, bank_cfg in config.get("banks", {}).items():
        normalized_bank_name = _norm_bank_match_text(bank_name)
        if normalized_bank_name and normalized_bank_name in normalized_name:
            return bank_name
        for pattern in bank_cfg.get("file_patterns", []):
            if _norm_bank_match_text(pattern) in normalized_name:
                return bank_name
    return "generic"


def detect_bank_from_path(path: Path, config: dict) -> str:
    normalized_path = _norm_bank_match_text(str(path))
    for bank_name, bank_cfg in config.get("banks", {}).items():
        if bank_name.lower() == "generic":
            continue
        if _norm_bank_match_text(bank_name) in normalized_path:
            return bank_name
        for pattern in bank_cfg.get("file_patterns", []):
            if _norm_bank_match_text(pattern) in normalized_path:
                return bank_name
    return detect_bank_from_filename(path.name, config)


def _try_read_csv_tilde_pipe(path: Path, base_kwargs: dict) -> pd.DataFrame | None:
    """HDFC credit card e-statements use ~|~ as delimiter and a long preamble."""
    try:
        lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
    except OSError:
        return None
    sample = lines[:220]
    if not any("~|~" in ln for ln in sample[:80]):
        return None
    header_idx: int | None = None
    for idx, line in enumerate(sample):
        if "~|~" not in line:
            continue
        upper = line.upper()
        if "DATE" in upper and ("AMT" in upper or "DESCRIPTION" in upper):
            header_idx = idx
            break
    if header_idx is None:
        return None
    kwargs = dict(base_kwargs)
    kwargs["sep"] = "~|~"
    kwargs["skiprows"] = list(range(header_idx))
    try:
        df = pd.read_csv(path, **kwargs)
        if df.empty or len(df.columns) < 3:
            return None
        return df
    except Exception:
        return None


def parse_file(path: Path, skip_rows: list[int] | None = None) -> pd.DataFrame:
    if path.suffix.lower() == ".csv":
        base_kwargs: dict = {
            "dtype": str,
            "engine": "python",
            "encoding": "utf-8",
            "on_bad_lines": "skip",
        }

        tilde_df = _try_read_csv_tilde_pipe(path, base_kwargs)
        if tilde_df is not None:
            return tilde_df

        # Try configured skip rows first, but still be tolerant to malformed rows.
        if skip_rows is not None:
            for sep in (",", ";", "\t", None):
                try:
                    kwargs = dict(base_kwargs)
                    kwargs["skiprows"] = skip_rows
                    kwargs["sep"] = sep
                    return pd.read_csv(path, **kwargs)
                except Exception:
                    continue

        # Auto-detect delimiter + header row for bank exports that include a preamble.
        try:
            lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
            sample = lines[:120]
            delimiter = max((",", ";", "\t"), key=lambda d: sum(line.count(d) for line in sample))
            header_idx = 0
            for idx, line in enumerate(sample):
                if line.count(delimiter) >= 1:
                    header_idx = idx
                    break
            kwargs = dict(base_kwargs)
            kwargs["sep"] = delimiter
            kwargs["skiprows"] = list(range(header_idx))
            return pd.read_csv(path, **kwargs)
        except Exception:
            pass

        # Final fallback: let pandas infer delimiter.
        kwargs = dict(base_kwargs)
        kwargs["sep"] = None
        return pd.read_csv(path, **kwargs)
    return pd.read_excel(path, dtype=str)


def _find_column(df: pd.DataFrame, names: list[str] | None) -> str | None:
    if not names:
        return None
    lowered = {col.lower(): col for col in df.columns}
    for name in names:
        if name.lower() in lowered:
            return lowered[name.lower()]
    for col in df.columns:
        for name in names:
            if name.lower() in col.lower():
                return col
    return None


def _parse_amount(value: object) -> Decimal:
    if pd.isna(value):
        return Decimal("0")
    cleaned = str(value or "").replace(",", "").strip()
    if not cleaned or cleaned.lower() == "nan":
        return Decimal("0")
    try:
        return Decimal(cleaned)
    except InvalidOperation:
        return Decimal("0")


def _parse_date(value: object) -> str:
    try:
        return str(parser.parse(str(value), dayfirst=True).date())
    except (TypeError, ValueError, OverflowError):
        return ""


def normalize_date_for_import_id(date: object) -> str:
    """ISO date only so import_row_id is stable across str vs Timestamp vs datetimes."""
    if date is None or (isinstance(date, float) and pd.isna(date)):
        return ""
    if isinstance(date, pd.Timestamp):
        return date.date().isoformat()
    s = str(date).strip()
    if not s or s.lower() == "nan":
        return ""
    if len(s) >= 10:
        head = s[:10]
        if head[4:5] == "-" and head[7:8] == "-":
            parts = head.split("-")
            if len(parts) == 3 and all(p.isdigit() for p in parts):
                return head
    try:
        return str(parser.parse(s, dayfirst=True).date())
    except (TypeError, ValueError, OverflowError):
        return s[:10] if len(s) >= 10 else s


def _amount_fingerprint_key(amount: object) -> str:
    a = amount if isinstance(amount, Decimal) else _parse_amount(amount)
    return str(a.quantize(Decimal("0.01")))


def import_row_id(account_id: str, date: object, amount: object, description: object) -> str:
    """
    Stable id for ON CONFLICT: same account + calendar date + amount + normalized narration.
    Re-uploading the same statement (any filename, e.g. upload_<ts>_foo.csv) does not insert again.
    """
    aid = str(account_id or "").strip()
    d = normalize_date_for_import_id(date)
    raw = f"{aid}|{d}|{_amount_fingerprint_key(amount)}|{normalize_description(description)}"
    return sha1_hash(raw)


def drop_excluded_descriptions(canon: pd.DataFrame) -> pd.DataFrame:
    """Remove rows whose description matches configured noise (e.g. card autopay credits)."""
    if canon.empty or "description" not in canon.columns:
        return canon
    desc_upper = canon["description"].astype(str).str.upper()
    mask = pd.Series(True, index=canon.index)
    for sub in EXCLUDED_DESCRIPTION_SUBSTRINGS:
        mask &= ~desc_upper.str.contains(sub.upper(), na=False, regex=False)
    return canon[mask].reset_index(drop=True)


def canonicalize(df: pd.DataFrame, config: dict, bank: str) -> pd.DataFrame:
    bank_cfg = config.get("banks", {}).get(bank, config.get("banks", {}).get("generic", {}))
    mappings = bank_cfg.get("mappings", {})
    date_col = _find_column(df, mappings.get("date"))
    desc_col = _find_column(df, mappings.get("description"))
    debit_col = _find_column(df, mappings.get("debit"))
    credit_col = _find_column(df, mappings.get("credit"))
    amount_col = _find_column(df, mappings.get("amount"))
    type_col = _find_column(df, mappings.get("type"))

    out = pd.DataFrame()
    out["raw_date"] = df[date_col] if date_col else ""
    out["description"] = df[desc_col].fillna("") if desc_col else df.iloc[:, 0].fillna("")

    if debit_col and credit_col:
        out["amount"] = df[credit_col].map(_parse_amount) - df[debit_col].map(_parse_amount)
    elif amount_col:
        amt_series = df[amount_col].map(_parse_amount)
        # HDFC credit card: AMT is always positive; "Cr" in Debit/Credit = payment (positive flow).
        if type_col:
            is_cr = df[type_col].astype(str).str.strip().str.lower().eq("cr")
            out["amount"] = amt_series.where(is_cr, -amt_series)
        else:
            out["amount"] = amt_series
    else:
        out["amount"] = Decimal("0")

    out["date"] = out["raw_date"].map(_parse_date)
    return out


def load_merchant_mappings_from_csv(paths: Paths) -> dict[str, str]:
    """Load token -> category from manual_mappings.csv only (no DB)."""
    mappings: dict[str, str] = {}
    if not paths.manual_csv.exists():
        return mappings
    with paths.manual_csv.open(newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        for row in reader:
            token = row.get("token", "").strip().upper()
            if token:
                mappings[token] = row.get("category", "").strip()
    return mappings


def load_merchant_mappings(paths: Paths) -> dict[str, str]:
    try:
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT token, category FROM merchant_mappings")
                rows = cur.fetchall()
            conn.commit()

        if rows:
            return {token: category for token, category in rows}
    except Exception:
        pass

    mappings = load_merchant_mappings_from_csv(paths)
    if not mappings:
        return mappings

    try:
        with get_connection() as conn:
            with conn.cursor() as cur:
                for token, category in mappings.items():
                    cur.execute(
                        """
                        INSERT INTO merchant_mappings (token, category, example)
                        VALUES (%s, %s, %s)
                        ON CONFLICT (token) DO NOTHING
                        """,
                        (token, category, None),
                    )
            conn.commit()
    except Exception:
        pass

    return mappings


def best_match(desc_clean: str, merchant_keys: list[str]) -> tuple[str | None, float]:
    if not merchant_keys:
        return None, 0
    match = process.extractOne(desc_clean, merchant_keys, scorer=fuzz.partial_ratio)
    if match:
        return match[0], float(match[1])
    return None, 0


def categorize_df(df: pd.DataFrame, map_tokens: dict[str, str]) -> pd.DataFrame:
    merchant_keys = list(map_tokens.keys())
    categories: list[str] = []
    merchants: list[str | None] = []

    for _, row in df.iterrows():
        desc = normalize_description(row["description"])
        # Before fuzzy tokens (e.g. OLA) can mis-match, pin known narrations.
        if re.search(r"\bSTARBUCKS\b", desc):
            categories.append("Dining")
            merchants.append(None)
            continue
        if re.search(r"\bFEATHER\s+WEIGHT\b|\bFEATHER\b.*\bWINES\b", desc):
            categories.append("Groceries")
            merchants.append(None)
            continue

        token, score = best_match(desc, merchant_keys)

        if token and score >= 70:
            categories.append(map_tokens[token])
            merchants.append(token)
            continue

        if re.search(r"\bSWIGGY\b|\bZOMATO\b|\bFOOD\b|RESTAURANT", desc):
            categories.append("Food:Delivery")
            merchants.append(None)
        elif re.search(r"\bDINEOUT\b", desc):
            categories.append("Dining")
            merchants.append(None)
        elif re.search(
            r"\bZEPTO\b|\bBLINKIT\b|\bETERNAL\b|\bBISTRO\b|\bGROCERY\b|\bBIGBASKET\b|\bMART\b|\bSUPERMARKET\b",
            desc,
        ):
            categories.append("Groceries")
            merchants.append(None)
        elif re.search(
            r"\bAMAZON\b|\bFLIPKART\b|\bWESTSIDE\b|\bZUDIO\b|\bHENNES\b|\bMAURITZ\b|\bLIFESTYLE\b|"
            r"\bLIFE\s+STYLE\b|\bINTERNATION\b|\bIGP\b",
            desc,
        ):
            categories.append("Shopping")
            merchants.append(None)
        elif re.search(
            r"\bREDBUS\b|\bYATRA\b|\bCLEARTRIP\b|\bGOIBIBO\b|\bEMT\s+FLIGHT\b|\bSB\s+GI\s+FLIGHT\b|\bCT\s+FLIGHT\b",
            desc,
        ):
            categories.append("Travel")
            merchants.append(None)
        elif re.search(r"\bJIO\b|\bRELIANCE\b", desc):
            categories.append("Telecom")
            merchants.append(None)
        elif re.search(r"\bBAJAJ\b|\bHERO\b", desc):
            categories.append("Vehicles")
            merchants.append(None)
        elif re.search(r"\bHDFC\b|\bSBI\b|\bSTATE BANK\b|\bAXIS\b", desc) and re.search(
            r"NEFT|IMPS|RTGS|UPI|FT |TRANSFER|PAYMENT", desc
        ):
            categories.append("Banking")
            merchants.append(None)
        elif re.search(r"\bUBER\b|\bOLA\b|\bTAXI\b", desc):
            categories.append("Transport:Taxi")
            merchants.append(None)
        else:
            categories.append("Uncategorized")
            merchants.append(None)

    result = df.copy()
    result["category"] = categories
    result["merchant"] = merchants
    return result


def insert_transactions(
    path: Path,
    canon: pd.DataFrame,
    config: dict,
    *,
    account_id: str,
    account_mask: str | None,
) -> int:
    inserted = 0
    source_bank = detect_bank_from_path(path, config)

    with get_connection() as conn:
        with conn.cursor() as cur:
            for _, row in canon.iterrows():
                import_id = str(row.get("import_id") or "").strip()
                if not import_id:
                    import_id = import_row_id(
                        account_id,
                        row.get("date", ""),
                        row.get("amount", Decimal("0")),
                        row.get("description", ""),
                    )
                txn_type = str(row.get("txn_type") or infer_txn_type(
                    str(row.get("description", "")),
                    row.get("amount", Decimal("0")),
                ))
                cur.execute(
                    """
                    INSERT INTO transactions (
                        id,
                        source_bank,
                        account_id,
                        account_mask,
                        date,
                        description,
                        merchant,
                        amount,
                        category,
                        txn_type,
                        import_id,
                        raw_file
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (import_id) DO NOTHING
                    """,
                    (
                        str(uuid.uuid4()),
                        source_bank,
                        account_id,
                        account_mask,
                        row.get("date") or None,
                        row.get("description", ""),
                        row.get("merchant"),
                        row.get("amount", Decimal("0")),
                        row.get("category", "Uncategorized"),
                        txn_type,
                        import_id,
                        path.name,
                    ),
                )
                if cur.rowcount:
                    inserted += 1
        conn.commit()

    return inserted


def import_canonical_csv_file(stored_path: Path, map_tokens: dict[str, str]) -> int:
    """
    Upsert transactions from an export-shaped CSV: date, description, amount,
    optional category, source_bank, merchant, account_mask, txn_type, import_id.
    """
    df = pd.read_csv(stored_path, dtype=str)
    if df.empty:
        return 0
    rename = {c: str(c).strip().lower().replace(" ", "_") for c in df.columns}
    df = df.rename(columns=rename)

    def series(name: str, default: str = "") -> pd.Series:
        if name in df.columns:
            return df[name].fillna("").astype(str)
        return pd.Series([default] * len(df))

    work = pd.DataFrame(
        {
            "raw_date": series("date"),
            "description": series("description"),
            "raw_amount": series("amount"),
            "category": series("category"),
            "source_bank": series("source_bank", "Imported"),
            "merchant": series("merchant"),
            "account_mask": series("account_mask"),
            "txn_type": series("txn_type"),
            "import_id": series("import_id"),
        }
    )
    work["date"] = work["raw_date"].map(_parse_date)
    work["amount"] = work["raw_amount"].map(_parse_amount)
    work = work[work["date"].astype(str).str.strip() != ""].reset_index(drop=True)
    if work.empty:
        return 0

    need_cat = work["category"].str.strip() == ""
    if need_cat.any():
        sub = work.loc[need_cat, ["description", "amount"]].copy()
        tagged = categorize_df(sub, map_tokens)
        work.loc[need_cat, "category"] = tagged["category"].values
        work.loc[need_cat, "merchant"] = tagged["merchant"].values

    work["category"] = work["category"].replace("", "Uncategorized")
    txn_list: list[str] = []
    for _, r in work.iterrows():
        tx = str(r.get("txn_type") or "").strip()
        txn_list.append(
            tx
            if tx
            else infer_txn_type(str(r.get("description", "")), r.get("amount", Decimal("0")))
        )
    work["txn_type"] = txn_list

    inserted = 0
    account_cache: dict[tuple[str, str], str] = {}
    with get_connection() as conn:
        with conn.cursor() as cur:
            for _, row in work.iterrows():
                bank = str(row.get("source_bank") or "Imported").strip() or "Imported"
                mask_raw = str(row.get("account_mask") or "").strip() or None
                cache_key = (bank, mask_raw or "")
                if cache_key not in account_cache:
                    label = f"{bank} · Import" + (f" · …{mask_raw}" if mask_raw else "")
                    account_cache[cache_key] = ensure_account(
                        conn,
                        bank=bank,
                        account_type="savings",
                        mask_last4=mask_raw,
                        label=label,
                    )
                aid = account_cache[cache_key]
                import_id = str(row.get("import_id") or "").strip()
                if not import_id:
                    import_id = import_row_id(
                        aid,
                        row.get("date", ""),
                        row.get("amount", Decimal("0")),
                        row.get("description", ""),
                    )
                mval = row.get("merchant")
                merchant_val = str(mval).strip() if mval is not None and str(mval).strip() else None
                cur.execute(
                    """
                    INSERT INTO transactions (
                        id,
                        source_bank,
                        account_id,
                        account_mask,
                        date,
                        description,
                        merchant,
                        amount,
                        category,
                        txn_type,
                        import_id,
                        raw_file
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (import_id) DO NOTHING
                    """,
                    (
                        str(uuid.uuid4()),
                        bank,
                        aid,
                        mask_raw,
                        row.get("date") or None,
                        row.get("description", ""),
                        merchant_val,
                        row.get("amount", Decimal("0")),
                        row.get("category", "Uncategorized"),
                        row.get("txn_type", "expense"),
                        import_id,
                        stored_path.name,
                    ),
                )
                if cur.rowcount:
                    inserted += 1
        conn.commit()
    return inserted


def iter_source_files(paths: Paths) -> list[tuple[Path, bool]]:
    """Return files to ingest as (path, should_archive_after_ingest)."""
    files: list[tuple[Path, bool]] = []

    for file_path in sorted(paths.incoming.iterdir()):
        if file_path.is_file() and file_path.suffix.lower() in SUPPORTED_EXTENSIONS:
            files.append((file_path, True))

    if paths.banks.exists():
        for file_path in sorted(paths.banks.rglob("*.csv")):
            if file_path.is_file():
                files.append((file_path, False))

    return files


def process_file(
    path: Path,
    config: dict,
    map_tokens: dict[str, str],
    paths: Paths,
    *,
    archive_after_process: bool = True,
    dry_run: bool = False,
) -> int:
    bank = detect_bank_from_path(path, config)
    bank_cfg = config.get("banks", {}).get(bank, {})
    skip_rows = bank_cfg.get("skip_rows")
    df = parse_file(path, skip_rows=skip_rows)
    canon = canonicalize(df, config, bank)
    # Drop summary/footer lines that did not produce a valid date.
    canon = canon[canon["date"].astype(str).str.strip() != ""].reset_index(drop=True)
    canon = drop_excluded_descriptions(canon)
    canon = categorize_df(canon, map_tokens)
    canon["source_bank"] = bank
    meta = resolve_account_metadata(path, bank, config)
    if dry_run:
        account_fp = synthetic_account_fingerprint_key(meta)
        aid: str | None = None
    else:
        with get_connection() as conn:
            aid = ensure_account(
                conn,
                bank=str(meta["bank"]),
                account_type=str(meta["account_type"]),
                mask_last4=meta["mask_last4"],
                label=str(meta["label"]),
            )
            account_fp = str(aid)
            conn.commit()

    txn_types: list[str] = []
    for _, row in canon.iterrows():
        txn_types.append(
            infer_txn_type(str(row.get("description", "")), row.get("amount", Decimal("0")))
        )
    canon["txn_type"] = txn_types
    canon["account_label"] = meta["label"]
    canon["account_type"] = meta["account_type"]
    canon["account_mask"] = meta["mask_last4"] or ""

    import_ids: list[str] = []
    for _, row in canon.iterrows():
        import_ids.append(
            import_row_id(account_fp, row.get("date"), row.get("amount"), row.get("description"))
        )
    canon["import_id"] = import_ids
    canon = canon.drop_duplicates(subset=["import_id"], keep="first").reset_index(drop=True)

    digest = sha1_file(path)[:12]
    logical = logical_stem_from_upload(path)
    normalized_output = paths.normalized / f"{digest}_{logical}_normalized.csv"
    canon.to_csv(normalized_output, index=False)
    if dry_run:
        return len(canon)

    mask_val = meta["mask_last4"] or None
    inserted = insert_transactions(path, canon, config, account_id=str(aid), account_mask=mask_val)
    if archive_after_process:
        shutil.move(str(path), paths.archive / path.name)
    return inserted


def run_once(dry_run: bool = False) -> list[tuple[str, int]]:
    paths = get_paths()
    config = load_bank_config(paths)
    map_tokens = (
        load_merchant_mappings_from_csv(paths)
        if dry_run
        else load_merchant_mappings(paths)
    )
    results: list[tuple[str, int]] = []

    for file_path, should_archive in iter_source_files(paths):
        inserted = process_file(
            file_path,
            config,
            map_tokens,
            paths,
            archive_after_process=should_archive,
            dry_run=dry_run,
        )
        results.append((file_path.name, inserted))

    return results


def watch_loop(
    poll_interval: int = 8,
    *,
    dry_run: bool = False,
    skip_existing_on_start: bool = False,
) -> None:
    paths = get_paths()
    config = load_bank_config(paths)
    map_tokens = (
        load_merchant_mappings_from_csv(paths)
        if dry_run
        else load_merchant_mappings(paths)
    )

    seen: set[str] = set()
    if skip_existing_on_start:
        seen = {str(file_path.resolve()) for file_path, _ in iter_source_files(paths)}
    while True:
        for file_path, should_archive in iter_source_files(paths):
            seen_key = str(file_path.resolve())
            if seen_key in seen:
                continue
            n = process_file(
                file_path,
                config,
                map_tokens,
                paths,
                archive_after_process=should_archive,
                dry_run=dry_run,
            )
            if dry_run:
                print(f"{file_path.name}: {n} row(s) -> normalized/")
            else:
                print(f"{file_path.name}: inserted {n} new transaction(s)")
            seen.add(seen_key)
        time.sleep(poll_interval)


def seed_demo_file() -> Path:
    paths = get_paths()
    fixture = paths.base / "tests" / "fixtures" / "SBI_dummy_statement.csv"
    destination = paths.incoming / fixture.name
    shutil.copy2(fixture, destination)
    return destination
