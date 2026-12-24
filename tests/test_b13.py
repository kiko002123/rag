import unittest
from app.reading import route, sections, validate, batches
from src.kb.enrich import PRIVILEGED_REPLY


class ReadingTests(unittest.TestCase):
    def test_paths(self):
        self.assertEqual(route("总结一下本文",True,"smart"),"read")
        self.assertEqual(route("详细解释第二点",True,"strict"),"read")
        self.assertEqual(route("总结本文",False,"smart"),"choose")
        self.assertEqual(route("Redis 的 RDB 和 AOF 有什么区别？",False,"smart"),"general")
        self.assertEqual(route("Redis 是什么",False,"strict"),"kb")
        self.assertEqual(route("我们公司的系统是什么",False,"smart"),"kb")
        self.assertEqual(route("报表空白怎么办",True,"smart"),"kb")
        self.assertEqual(route("你好",False,"smart"),"hello")

    def test_position_and_security(self):
        book=dict(document_id="abc",version=2,title="示例",segments=[
            dict(kind=k,position=i,end=i,md=t) for i,(k,t) in enumerate([
                ("heading","## 现象"),("text","蓝色区域缺少数据。"),
                ("restricted",PRIVILEGED_REPLY),("image","asset:fake"),
                ("heading","## 范围"),("text","西区数据完整。")])])
        units=sections(book)
        self.assertEqual([x["block_start"] for x in units],[1,5])
        self.assertEqual(len(list(batches(units,1))),2)
        self.assertTrue(validate("蓝色区域缺少数据。",[1],units,[]))
        self.assertFalse(validate("蓝色区域缺少数据。",[9],units,[]))
        self.assertFalse(validate("升级数据库并重启服务",[1],units,[]))
        self.assertFalse(validate("FAKE_SERVER_93821 故障",[1],units,[]))


    def test_only_native_toc(self):
        from lxml.etree import fromstring
        from src.kb.parsing.word import generated_toc
        body=fromstring(b'<body><sdt><sdtContent><p><instrText> TOC </instrText></p></sdtContent></sdt></body>')
        self.assertTrue(generated_toc(body[0],body))
        body[0][0][0][0].text="OTHER"
        self.assertFalse(generated_toc(body[0],body))


class TaskChecks(unittest.IsolatedAsyncioTestCase):
    async def test_same_version_cache_and_recheck(self):
        from app.workspace import Cache,summarize
        from types import SimpleNamespace as NS
        class Model:
            model="fixture"
            calls=0
            summaries=Cache()
            cache=Cache()
            async def write(self,system,data):
                self.calls+=1
                return {"points":[dict(text="蓝区空白。",ids=[1]),dict(text="虚假出处",ids=[8])]}
        async def progress(*args):
            pass
        b=dict(document_id="abc",title="示例",version=1,markdown="蓝区空白。",
               segments=[dict(md="蓝区空白。",kind="text",position=3,end=4)])
        chat=Model()
        request=NS(question="总结一下本文",refresh=False)
        a=await summarize(chat,b,request,[],progress)
        self.assertEqual(len(a["points"]),1)
        c=await summarize(chat,b,request,[],progress)
        self.assertTrue(c["cached"])
        self.assertNotEqual(a["answer_id"],c["answer_id"])
        b["version"]=2
        await summarize(chat,b,request,[],progress)
        self.assertEqual(chat.calls,2)

    async def test_guard(self):
        from app.workspace import safe_explanation
        self.assertFalse(safe_explanation("请执行修改数据库操作",[]))
        self.assertFalse(safe_explanation("内部案例说明了问题",[]))
        self.assertFalse(safe_explanation("UNKNOWN_XYZ 出现问题",[]))
        self.assertTrue(safe_explanation("缓存用空间换时间。",[]))

    async def test_version_only(self):
        from unittest.mock import patch
        from types import SimpleNamespace as NS
        from src.kb.parsing.formats import parse_document
        raw=NS(filename="one.docx",content_hash="ok",ref=NS(external_id="one.docx"))
        source=NS(id="b11-demo",published_hashes={"one.docx":"ok"})
        for state,digest,expected in [("draft","ok","draft"),("unknown","changed","unknown"),
                                      ("unknown","ok","published"),("archived","ok","archived")]:
            raw.content_hash=digest
            with patch("src.kb.parsing.formats.parse_word",return_value=NS(release_status=state)):
                self.assertEqual(parse_document(raw,source).release_status,expected)
