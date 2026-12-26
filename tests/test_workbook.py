"""Offline workbook comparisons and bounded correction through the ordinary compute path."""
from base64 import b64encode
from io import BytesIO
import unittest
from unittest.mock import Mock

from openpyxl import Workbook

from xbot import ai, quality


def sheet(*, index=None, append=False, freeze=None, links=True, rename=False):
    book = Workbook()
    ws = book.active
    ws.title = "月度记录"
    header = ["月份", "数量", "说明"]
    if rename:
        header[0] = "统计月份"
    if index is not None:
        header.insert(0, index)
    if append:
        header.append("累计")
    ws.append(header)
    for offset in range(3):
        row = [f"{offset+1}月", offset * 2, "参考说明"]
        if index is not None:
            row.insert(0, offset)
        if append:
            col = "B" if index is None else "C"
            row.append(f"=SUM({col}2:{col}{offset+2})")
        ws.append(row)
        if links:
            ws.cell(offset + 2, 3 + int(index is not None)).hyperlink = f"https://example.org/detail/{offset}"
    ws.freeze_panes = freeze or ("B2" if index is None else "C2")
    hidden = book.create_sheet("内部工作表")
    hidden.sheet_state = "hidden"
    hidden.append(["未展示的列"])
    data = BytesIO()
    book.save(data)
    return data.getvalue()


def attachment(raw):
    url = "data:" + ai.DOCUMENTS[".xlsx"] + ";base64," + b64encode(raw).decode()
    return {"type": "input_file", "filename": "表格.xlsx", "file_data": url}


def produced():
    return {"output": [
        {"type": "code_interpreter_call", "status": "completed", "container_id": "cntr_tmp"},
        {"type": "message", "content": [{"type": "output_text", "text": "结果", "annotations": [
            {"type": "container_file_citation", "container_id": "cntr_tmp", "file_id": "cfile_out",
             "filename": "结果.xlsx"}]}]},
    ]}


class WorkbookTests(unittest.TestCase):
    goal = "保留原表和链接，在末尾增加一列累计值。"

    def setUp(self):
        self.original = sheet()
        self.parts = [attachment(self.original)]
        self.api = Mock()
        self.api.respond.return_value = produced()
        self.plan = {"formats": ["xlsx"], "request": self.goal}

    def compute(self, goal):
        return ai._compute(self.api, "chosen", self.plan, goal, self.parts, "", [])

    def test_shifted_index_retries_from_the_same_attachment(self):
        good = sheet(append=True)
        self.api.request.side_effect = [sheet(index="index", append=True), good]
        self.assertEqual(self.compute(self.goal), ("", [("结果.xlsx", good)]))
        self.assertEqual(self.api.respond.call_count, 2)
        for operation in self.api.respond.call_args_list:
            model, messages, _, tools = operation.args
            self.assertEqual((model, tools), ("chosen", [ai.CODE]))
            parts = messages[0]["content"]
            self.assertEqual(parts[1:], [attachment(self.original)])
            prompt = parts[0]["text"]
            self.assertIn('"月份", "数量", "说明"', prompt)
            self.assertIn("B2", prompt)
            self.assertNotIn("未展示的列", prompt)
            self.assertNotIn("example.org", prompt)
            self.assertNotIn("参考说明", prompt)
        self.assertIn("整体右移", prompt)
        self.assertEqual(self.api.request.call_count, 2)
        self.api.http.request.assert_not_called()

    def test_unrepaired_layout_is_not_delivered(self):
        self.api.request.return_value = sheet(index="", append=True)
        with self.assertRaisesRegex(ai.Problem, "索引"):
            self.compute(self.goal)
        self.assertEqual(self.api.respond.call_count, 2)

    def test_preservation_is_scoped(self):
        layout = quality.workbook_layout(self.original)
        for expected, data in [("冻结", sheet(freeze="A2")), ("超链接", sheet(links=False)),
                               ("列名", sheet(rename=True))]:
            with self.assertRaisesRegex(quality.Invalid, expected):
                quality.check_workbook_edit(layout, [("result.xlsx", data)], self.goal)
        for command, data in [("新增 index 列", sheet(index="index")),
                              ("重做一个汇总表", sheet(links=False, index="index")),
                              ("保留原表，修改表头", sheet(rename=True)),
                              ("分析数据", sheet(rename=True, freeze="A2", links=False))]:
            quality.check_workbook_edit(layout, [("result.xlsx", data)], command)
        data = sheet(index="index")
        quality.check_workbook_edit(quality.workbook_layout(data), [("out.xlsx", data)], self.goal)

    def test_analysis_without_workbook_output_uses_ordinary_compute(self):
        self.api.respond.return_value = produced()
        plan = {"formats": [], "request": "计算合计"}
        self.assertEqual(ai._compute(self.api, "chosen", plan, "计算", self.parts, "", []), ("结果", []))
        message = self.api.respond.call_args.args[1][0]["content"][0]["text"]
        self.assertNotIn("工作表结构", message)
        self.api.request.assert_not_called()

    def test_multiple_workbooks_are_not_mistaken_for_a_single_original(self):
        self.parts.append(attachment(sheet(index="index")))
        self.api.request.return_value = sheet(links=False, index="index")
        self.compute("合并汇总")
        self.assertEqual(self.api.respond.call_count, 1)


if __name__ == "__main__":
    unittest.main()
