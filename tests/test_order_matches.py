from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import NamedTuple
import unittest

import openpyxl
import pandas as pd

import app
from order_progress import link_operations
from rework_targets import read_targets, save_targets, load_targets, match_targets


class Item(NamedTuple):
    request: str
    due: str
    code: str
    name: str
    initial: str

    @property
    def detail_key(self):
        return self.due, "고객", self.initial, self.code, self.name


class OrderMatchTests(unittest.TestCase):
    def test_multi_sheet_rework_and_replacement(self):
        book = openpyxl.Workbook()
        for sheet in (book.active, book.create_sheet("전산"), book.create_sheet("확인")):
            sheet.append(["용기변경"])
            sheet.append([None, "이니셜", "납기", "중국향 품목코드", "일본향 재고코드", "지정 LOTNO"])
            sheet.append([1, "aa100", "2027-01-15", "P1234-01.25", "P5999", sheet.title])
            sheet.append(["합계", None, None, None, None, None])
        content = BytesIO()
        book.save(content)
        entries = read_targets("신규.xlsx", content.getvalue())
        self.assertEqual(len(entries), 3)
        key = ("2027-01-20", "고객", "AA100", "T1234", "품목명")
        matched, check = match_targets(entries, [("AA100", "P1234-01.25", key)])
        self.assertEqual(matched, {key})
        self.assertTrue(all(r["결과"] == "재작업대상" for r in check))
        self.assertFalse(match_targets(entries, [("AA100", "P1234-01.00", key)])[0])
        with TemporaryDirectory() as tmp:
            target = Path(tmp) / "active.json"
            save_targets(entries, target)
            save_targets(entries[:1], target)
            self.assertEqual(load_targets(target), entries[:1])

    def test_external_injection_uses_the_same_order_once(self):
        item = Item("SO1", "2027-01-20", "T1111", "품목명", "A1")
        base = dict(so_id=item.request, due_date=item.due, item_cd=item.code, demand_item_name=item.name,
                    initial=item.initial, demand_item_id="T1111-02", demand_id="D1", seq=1)
        final = dict(base, oper_id="80", res_id="F002-80", item_id="P1111-02", res_site_id="C관", plan_qty=5)
        external = dict(base, oper_id="10", res_site_id="A관(1공장)", item_id="R1111", plan_qty=17)
        items = {item: [10, 4]}
        aliases, sites = link_operations(
            [final, final, external, dict(external, res_site_id="S관", plan_qty=3),
             dict(external, seq=2), dict(external, so_id="SO2"), dict(external, demand_id="D2"),
             dict(external, res_site_id="C관"), dict(external, demand_item_id="T1111-03")],
            items, lambda site: site == "C관", str,
        )
        self.assertEqual(items[item], [10, 24])
        self.assertEqual(sites[item.detail_key], {"A관": 17, "S관": 3})
        self.assertIn(("A1", "P1111-02", item.detail_key), aliases)

    def test_backward_rows_do_not_multiply_external_quantity(self):
        base = dict(initial="AA", demand_id="D", demand_item_id="T1", due_date="2027-01-20")
        final = dict(base, oper_cd=80, res_site_id="C관", item_id="P1", backward_qty=30)
        injection = dict(base, oper_cd=10, res_site_id="A관", item_id="R1", backward_qty=15)
        ops = pd.DataFrame([final, final, injection, dict(injection, demand_id="OTHER")])
        row = {"이니셜":"AA", "품목코드":"P1", "수요품목코드":"T1", "납기일":"2027-01-20", "사출 부족수량":2}
        result = app.attach_external_injection(pd.DataFrame([row, row]), ops)
        self.assertEqual(result["타관 사출"].sum(), 15)
        self.assertEqual(result["사출 부족수량"].sum(), 19)
