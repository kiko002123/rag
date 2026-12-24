import unittest
from src.kb.edition import grid, visible, build
from src.kb.parsing.word import WordBlock
from src.kb.enrich import PRIVILEGED_REPLY


class Edition(unittest.TestCase):
    def test_caption_and_real_header(self):
        title,md=grid([["修订记录"]*3,["日期","经办","说明"],["昨天","甲","A|B"]])
        self.assertEqual(title,"修订记录")
        self.assertNotIn("修订记录",md)
        self.assertIn("| 日期 | 经办 | 说明 |",md)
        self.assertIn(r"A\|B",md)

    def test_cover(self):
        title,md=grid([["文档发布说明"]*2,["文档名称","样例"],["产品版本","V1.0"]])
        self.assertIn("| 字段 | 内容 |",md)
        self.assertIn("| 文档名称 | 样例 |",md)

    def test_private_never_restored(self):
        raw=[WordBlock((),1,"paragraph","重启测试服务"),WordBlock((),2,"paragraph","密码：example")]
        masked=[WordBlock((),1,"paragraph",PRIVILEGED_REPLY)]
        edition=build(raw,masked,{}, {}, {}, "docx","样例")
        for elevated in (False,True):
            data=visible(edition,elevated)
            self.assertEqual("重启测试服务" in str(data),elevated)
            self.assertNotIn("example",str(data))
            self.assertNotIn(PRIVILEGED_REPLY,str(data))


    def test_word_merged_caption(self):
        from docx import Document
        from io import BytesIO
        from types import SimpleNamespace
        from src.kb.parsing.word import parse_word
        file=Document()
        file.add_heading("(V3.0)",level=1)
        file.add_paragraph("仅供内部使用")
        t=file.add_table(rows=3,cols=3)
        t.cell(0,0).merge(t.cell(0,2)).text="修订记录"
        for r,cells in enumerate([["日期","作者","备注"],["周一","同事","补充说明"]],1):
            for j,value in enumerate(cells):
                t.cell(r,j).text=value
        out=BytesIO()
        file.save(out)
        parsed=parse_word(SimpleNamespace(content=out.getvalue(),filename="fixture.docx",ref=SimpleNamespace(document_id="test")))
        headings={s.key:(s.position,s.title) for s in parsed.report.sections}
        data=visible(build(parsed.blocks,parsed.blocks,headings,{},parsed.reading_tables,"docx","测试白皮书"),False)
        self.assertEqual(data["edition"],"V3.0")
        self.assertEqual(data["markdown"].count("修订记录"),1)
        self.assertEqual(sum(p["kind"]=="meta" for p in data["segments"]),1)
        self.assertNotIn("表头｜",data["markdown"])

    def test_source_specific_names_stay_out(self):
        from src.kb.parsing.redaction import Redaction
        raw=[WordBlock((),1,"paragraph","重启虚构甲方服务")]
        masked=[WordBlock((),1,"paragraph",PRIVILEGED_REPLY)]
        edition=build(raw,masked,{}, {}, {}, "docx","样例",Redaction.for_names(["虚构甲方"]))
        self.assertNotIn("虚构甲方",str(visible(edition,True)))
