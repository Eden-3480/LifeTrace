import tempfile
import unittest
from pathlib import Path

from hub_adapters import convert


class Adapters(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "test.csv"

    def test_templates(self):
        folder = Path(__file__).parent / "examples/hub"
        self.assertEqual(convert(folder / "phone.csv")[0]["data"]["app"], "org.example.reader")
        a, b = convert(folder / "health.csv")
        self.assertTrue(a["start"].endswith("+08:00"))
        self.assertEqual(b["start"], b["end"])

    def test_alipay(self):
        self.path.write_bytes("""导出说明
交易时间,交易分类,交易对方,收/支,金额,交易状态,交易订单号
2026-01-01 00:00:00,购物,店,支出,3.01,交易成功,123
2026-01-01 00:00:00,购物,店,支出,3.01,交易成功,123
2026-01-01 00:01:00,退款,店,不计收支,3.01,退款成功,123
2026-01-01 00:02:00,购物,店,支出,3.01,交易关闭,456
""".encode("gb18030"))
        a, b = convert(self.path)
        self.assertEqual(a["source"], "alipay")
        self.assertEqual(a["data"]["amount_fen"], 301)
        self.assertEqual(b["data"]["direction"], "refund")
        self.assertEqual(a, convert(self.path)[0])

    def test_wechat(self):
        from openpyxl import Workbook
        book = Workbook()
        book.active.append(["交易时间", "交易类型", "交易对方", "收/支", "金额（元）", "当前状态", "交易单号"])
        book.active.append(["2026-01-01 00:00:00", "购物", "店", "支出", "¥1,020.01", "已退款", "100"])
        path = self.path.with_suffix(".xlsx")
        book.save(path)
        a, = convert(path)
        self.assertEqual(a["source"], "wechat")
        self.assertEqual(a["data"]["amount_fen"], 102001)
        self.assertEqual(a["data"]["direction"], "expense")

    def test_apple(self):
        from defusedxml.common import EntitiesForbidden
        path = self.path.with_suffix(".xml")
        path.write_text("""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE HealthData [<!ELEMENT HealthData (Record*)>]>
<HealthData><Record type="HKCategoryTypeIdentifierSleepAnalysis" sourceName="watch"
startDate="2026-01-01 00:00:00 +0800" endDate="2026-01-01 01:00:00 +0800"
value="HKCategoryValueSleepAnalysisAsleepCore"/></HealthData>""")
        a, = convert(path)
        self.assertEqual(a["data"]["value"], 60)
        path.write_text('<!DOCTYPE HealthData [<!ENTITY x "x">]><HealthData>&x;</HealthData>')
        with self.assertRaises(EntitiesForbidden):
            convert(path)
