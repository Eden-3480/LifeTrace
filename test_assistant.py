import os
import unittest
from unittest.mock import patch
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication
import assistant_page as ai
import activity


class AssistantTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        store = activity.Store(":memory:")
        self.addCleanup(store.db.close)
        self.page = ai.AssistantPage(SimpleNamespace(store=store))
        self.addCleanup(self.page.deleteLater)
        day = self.page.dates[1].date().toString("yyyy-MM-dd")
        store.db.execute("INSERT INTO activity_intervals VALUES(?,?,?,?,?,?)",
                         ("abc", day, "code.exe", 1, 11, 0))
        store.db.execute("INSERT INTO notes VALUES(?,?,?,?,?)", ("n", day, "12:00", "secret", "private"))
        self.page.query.setText("开发")

    @patch("assistant_page.request_model")
    def test_preview(self, mock):
        p = self.page
        p.preview()
        self.assertIn("code.exe", p.output.toPlainText())
        self.assertNotIn("secret", p.output.toPlainText())
        p.mode.setCurrentText("GPT 问答")
        p.key.setText("fake-key")
        p.preview()
        self.assertNotIn("fake-key", p.output.toPlainText())
        p.sources[2].setChecked(True)
        p.submit()
        mock.assert_not_called()
        p.preview()
        self.assertIn("secret", p.output.toPlainText())
        mock.return_value = {"choices":[{"message":{"content":"answer"}}]}
        p.submit()
        p.lock()
        p.job.get(timeout=2)
        p.job.put("answer")
        p.poll()
        self.assertFalse(p.busy())
        self.assertEqual(p.key.text()+p.query.text()+p.output.toPlainText(), "")
        mock.assert_called_once()

    @patch("assistant_page.urllib.request.build_opener")
    def test_local(self, build):
        build.return_value.open.return_value.__enter__.return_value.read.return_value = b"{}"
        ai.request_model(ai.MODES["Ollama 问答"][0], b"{}", "ignored")
        self.assertFalse(build.return_value.open.call_args.args[0].has_header("Authorization"))
        self.assertIsNone(ai.NoRedirect().redirect_request(None))

    def test_ranking(self):
        docs = ["notes", "开发项目"]
        self.assertEqual(ai.rank("开发工作", docs)[0], docs[1])
        result = ai.interpret({"embeddings":[[1,0],[0,1],[1,0]]},docs,"/embed")
        self.assertLess(result.index("开发项目"), result.index("notes"))
        self.assertIn("answer", ai.interpret({"message":{"content":"answer"}},docs,"/chat"))
