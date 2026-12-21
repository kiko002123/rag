import unittest
from unittest.mock import Mock
from types import SimpleNamespace
from PIL import Image
from src.kb.parsing.formats import parse_document
from src.kb.providers.objects import ObjectStore
from pathlib import Path
from tempfile import TemporaryDirectory
from hashlib import sha256

from app import api
from src.kb.parsing.redaction import Redaction
from src.kb.connectors.local_folder import LocalFolder
from src.kb.connectors.policy import SourcePolicy
from src.kb.sync import prepare
from src.kb.enrich import load_processing


class Integration(unittest.TestCase):
    def test_documents(self):
        with TemporaryDirectory() as folder:
            for suffix in ('txt','md'):
                path = Path(folder)/('合成.'+suffix)
                path.write_text('# 处理步骤\n核对模拟仓库的库存数量。',encoding='utf8')
            policy = SourcePolicy(id='demo',type='local_folder',path=folder,include=['*.txt','*.md'],
                                  permission_mode='all_visible',doc_type='case')
            loader = LocalFolder()
            refs = loader.list_documents(policy)
            self.assertEqual(len(refs),2)
            for ref in refs:
                self.assertFalse(prepare(loader,policy,ref,Redaction.for_names([]),load_processing()).eligible)
                digest = sha256(loader.fetch(ref).content).hexdigest()
                allowed = policy.model_copy(update={'published_hashes':{ref.external_id:digest}})
                doc = prepare(loader,allowed,ref,Redaction.for_names([]),load_processing())
                self.assertTrue(doc.eligible)
                self.assertEqual(doc.blocks[0].metadata['location_unit'],'line')
                self.assertEqual(doc.blocks[0].metadata['block_start'],2)
                self.assertEqual(doc.blocks[0].metadata['section_kind'],'steps')

    def test_scan_pdf_not_treated_as_human_evidence(self):
        with TemporaryDirectory() as folder:
            f=Path(folder)/"sample.pdf"
            Image.new("RGB",(240,120),"white").save(f)
            policy=SourcePolicy(id="demo",type="local_folder",path=folder,include=["*.pdf"],
                                permission_mode="all_visible",doc_type="case")
            loader=LocalFolder()
            ref=loader.list_documents(policy)[0]
            doc=parse_document(loader.fetch(ref),policy)
            self.assertEqual(doc.report.image_positions,[1])
            self.assertEqual(len(doc.images),1)
            self.assertEqual(doc.blocks,[])
            self.assertEqual(doc.images[0].position,1)
            self.assertEqual(doc.report.sections[0].title,"第1页")

    def test_text_layer_pdf(self):
        stream = b"BT /F1 12 Tf 30 120 Td (Example) Tj ET"
        bodies = [
            b"<< /Type /Catalog /Pages 2 0 R >>",
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 200] /Contents 4 0 R "
            b"/Resources << /Font << /F1 5 0 R >> >> >>",
            b"<< /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream),
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        ]
        data = b"%PDF-1.4\n"
        offsets = []
        for index, body in enumerate(bodies, 1):
            offsets.append(len(data))
            data += b"%d 0 obj\n%s\nendobj\n" % (index, body)
        start = len(data)
        data += b"xref\n0 6\n0000000000 65535 f \n"
        data += b"".join(b"%010d 00000 n \n" % pos for pos in offsets)
        data += b"trailer << /Size 6 /Root 1 0 R >>\nstartxref\n%d\n" % start + b"%%EOF"
        with TemporaryDirectory() as folder:
            (Path(folder) / "text.pdf").write_bytes(data)
            policy = SourcePolicy(id="demo", type="local_folder", path=folder, include=["*.pdf"],
                                  permission_mode="all_visible", doc_type="case")
            loader = LocalFolder()
            doc = parse_document(loader.fetch(loader.list_documents(policy)[0]), policy)
            self.assertEqual(doc.blocks[0].text, "Example")
            self.assertEqual(doc.images, [])

    def test_private_object_paths_only(self):
        client=Mock()
        client.stat_object.return_value.size=3
        raw=SimpleNamespace(ref=SimpleNamespace(source_id="x",document_id="y"),
                            content_hash="z",content=b"abc",mime="text/plain")
        paths=ObjectStore(client,"bucket").archive(raw,[])
        self.assertEqual(paths,{"source":"rag-b11/x/y/z/source"})
        client.put_object.assert_not_called()

    def test_follow_up(self):
        data=api.DialogueQuestion(question='第二种',previous=dict(answer_id='00000000-0000-0000-0000-000000000001',
                               questions=['哪个区域？'],options=['东区','西区']))
        self.assertEqual(data.resolved_question(),'西区')
        self.assertEqual(data.model_copy(update={'question':'第四种'}).resolved_question(),'第四种')
