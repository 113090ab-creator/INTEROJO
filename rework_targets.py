"""Read a replaceable list of rework assignments without changing order quantities."""

import json
from io import BytesIO
from pathlib import Path
from tempfile import NamedTemporaryFile
from zipfile import BadZipFile, ZipFile

from openpyxl import load_workbook

TARGET = "재작업대상"
STORE = Path(__file__).resolve().parent / ".local_cache" / "rework_targets.json"


def norm(value):
    return "".join(str(value or "").split()).upper()


def read_targets(filename: str, content: bytes) -> list[dict]:
    # Neither the worksheet name nor the column position identifies an assignment.
    try:
        with ZipFile(BytesIO(content)) as archive:
            if sum(part.file_size for part in archive.infolist()) > 80_000_000:
                raise ValueError("압축 해제한 파일이 너무 큽니다.")
        book = load_workbook(BytesIO(content), read_only=True, data_only=True, keep_links=False)
    except (BadZipFile, KeyError, OSError) as exc:
        raise ValueError(f"{filename} 파일을 열 수 없습니다.") from exc
    entries = []
    try:
        for sheet in book:
            indices = None
            for number, row in enumerate(sheet.iter_rows(values_only=True), 1):
                if indices is None:
                    if number > 40:
                        break
                    labels = [norm(v) for v in row]
                    codes = [i for i, label in enumerate(labels)
                             if label.endswith("품목코드") or label in ("P코드", "생산품목")]
                    if "이니셜" not in labels or not codes:
                        continue
                    if len(codes) > 1:
                        raise ValueError(f"{sheet.title}에서 대상 품목코드 열을 하나만 지정해 주세요.")
                    indices = {"이니셜": labels.index("이니셜"), "품목코드": codes[0]}
                    for label, choices in {
                        "목록 납기": ("목록납기", "납기", "납기일", "납기일자"),
                        "LOT": ("지정LOTNO", "LOTNO", "LOT"),
                    }.items():
                        for name in choices:
                            if name in labels:
                                indices[label] = labels.index(name)
                                break
                    continue
                info = {label: norm(row[i]) for label, i in indices.items()}
                if not info["이니셜"] and not info["품목코드"]:
                    continue
                if not info["이니셜"] or not info["품목코드"]:
                    raise ValueError(f"{sheet.title} {number}행의 이니셜 또는 품목코드가 비어 있습니다.")
                entries.append({**info, "시트": sheet.title, "파일": filename})
    finally:
        book.close()
    if not entries:
        raise ValueError(f"{filename}에서 이니셜과 품목코드가 있는 대상 행을 찾지 못했습니다.")
    return entries


def save_targets(entries, path=STORE):
    path.parent.mkdir(exist_ok=True, parents=True)
    with NamedTemporaryFile(mode="w", dir=path.parent, encoding="utf-8", delete=False) as tmp:
        json.dump(entries, tmp, ensure_ascii=False)
    Path(tmp.name).replace(path)


def load_targets(path=STORE):
    if not path.exists():
        return []
    return json.loads(path.read_text(encoding="utf-8"))


def match_targets(entries, aliases):
    """A changed due date is allowed only for a unique order and full SKU."""
    by_key = {}
    for initial, sku, detail in aliases:
        by_key.setdefault((norm(initial), norm(sku)), set()).add(tuple(detail))
    selected, checks = set(), []
    for entry in entries:
        matches = by_key.get((entry["이니셜"], entry["품목코드"]), set())
        if len(matches) > 1:
            due = entry.get("목록 납기", "")[:10]
            dated = {m for m in matches if m[0] == due}
            if dated:
                matches = dated
        if len(matches) == 1:
            match = next(iter(matches))
            selected.add(match)
            status, date, code = TARGET, match[0], match[3]
        else:
            status, date, code = ("복수 후보" if matches else "미연결"), "", ""
        checks.append({"결과": status, "APS 납기": date, "표시코드": code, **entry})
    return selected, checks
