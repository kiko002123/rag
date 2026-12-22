import unittest
from dataclasses import replace

from src.kb.domain import RankedChunk
from src.kb.retrieval import nested_evidence, step_map


class NestedEvidence(unittest.TestCase):
    def setUp(self):
        self.symptom = RankedChunk("a","",dict(kb_source_id="s",kb_document_id="d",case_id="c",
            source_version=1,section="合成 / 问题描述",section_kind="symptom"),None)
        self.action = self.row("b","合成 / 处理步骤 / 问题解决","steps")
        self.diagnosis = self.row("c","合成 / 处理步骤 / 排查思路","diagnosis")

    def row(self,key,path,kind):
        return replace(self.symptom,id=key,metadata=dict(self.symptom.metadata,section=path,section_kind=kind))

    def test_one_group(self):
        self.assertFalse(step_map([self.symptom],[self.action]))
        self.assertEqual(nested_evidence(self.symptom,[self.diagnosis,self.action]),[self.action,self.diagnosis])
        self.assertEqual(nested_evidence(self.symptom,[self.diagnosis]),[self.diagnosis])

    def test_no_crossing(self):
        other=self.row("d","合成 / 场景乙 / 处理步骤","steps")
        self.assertFalse(nested_evidence(self.symptom,[other]))
        self.assertFalse(nested_evidence(self.symptom,[self.action,other]))
        for k in ("kb_source_id","kb_document_id","source_version","case_id"):
            foreign=replace(self.action,metadata={**self.action.metadata,k:"different"})
            self.assertFalse(nested_evidence(self.symptom,[foreign]))
        self.assertFalse(nested_evidence(self.symptom,[self.row("e","其他 / 处理步骤 / 问题解决","steps")]))
