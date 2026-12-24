import unittest
from src.kb.reader import render
from src.kb.parsing.word import WordBlock
from src.kb.enrich import PRIVILEGED_REPLY


class Reader(unittest.TestCase):
    def test_table_and_code(self):
        rows=[WordBlock((),1,"table_row","表头｜日期｜状态"),
              WordBlock((),1,"table_row","日期：周一｜状态：完成"),
              WordBlock((),2,"table_row","表头｜docker ps | grep sample")]
        text=render(rows,{}, {}, "docx")[0]
        self.assertIn("| 周一 | 完成 |",text)
        self.assertIn("docker ps | grep sample",text)
        self.assertNotIn("表头",text)

    def test_reader_positions(self):
        rows=[WordBlock((),i,"paragraph",PRIVILEGED_REPLY) for i in (4,5)]
        text,parts=render(rows,{}, {6:["img"]},"txt")
        self.assertEqual(text.count(PRIVILEGED_REPLY),1)
        self.assertEqual(parts[-1]["position"],6)
        self.assertEqual(parts[0]["end"],5)

    def test_md_table_and_fence(self):
        lines=["| key | value |","| --- | --- |","| a | b |","~~~bash","--flag","~~~"]
        blocks=[WordBlock((),i,"table_row" if i<3 else "paragraph",v) for i,v in enumerate(lines)]
        md,parts=render(blocks,{},{},"md")
        self.assertEqual(md,"\n".join(lines))
        self.assertEqual(parts[0]["end"],5)

    def test_ocr_in_markdown(self):
        md,parts=render([WordBlock((),1,"ocr","TEST TEXT")],{}, {1:["a"]},"pdf")
        self.assertIn("TEST TEXT",md)
        self.assertEqual([x["kind"] for x in parts],["ocr","image"])

    def test_gate_and_image(self):
        from types import SimpleNamespace as NS
        from src.kb.reader import projection
        raw=NS(content_hash="one",filename="test.docx")
        doc=NS(eligible=True,content_hash="one",report={"release_status":"published",
            "image_status":{"review_items":[dict(digest="a",ocr_status="high_risk")]}},
            reading_blocks=[],reading_headings={},quarantined=[])
        args=(doc,raw,NS(images=[NS(position=2,digest="a",mime="image/png")]),dict(source="s",a="x"))
        md,_,_,files=projection(*args)
        self.assertNotIn("x",md)
        self.assertFalse(files["source"]["allowed"])
        self.assertFalse(files["a"]["allowed"])
        doc.report["release_status"]="unknown"
        with self.assertRaises(ValueError):
            projection(*args)
        doc.report["release_status"]="published"
        raw.content_hash="two"
        with self.assertRaises(ValueError):
            projection(*args)
