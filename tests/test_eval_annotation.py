import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from eval.annotation import create_app
from eval.annotation_forms import IDS, CaseDraft, SourceDraft, SuiteDraft, compile_suite, historical_reference
from eval.datasets.schema import load_rubrics


QUESTION = 'Synthetic fixture question'


def source_table(headers, cells):
    return '\n'.join([
        '| ' + ' | '.join(headers) + ' |',
        '| ' + ' | '.join(['---'] * len(headers)) + ' |',
        *(f'| {number} | ' + ' | '.join(cells) + ' |' for number in IDS),
    ])


def write_reference_docs(root):
    (root / 'docs').mkdir()
    questions = source_table(('编号', '测试问题', '预期行为与判定要点'), (QUESTION, 'Reference note'))
    (root / 'PRD.md').write_text(questions, encoding='utf-8')
    (root / 'docs' / 'evaluation-expansion.md').write_text(questions, encoding='utf-8')
    (root / 'docs' / 'evaluation-pilot.md').write_text(source_table(
        ('PRD 题号', '预期状态', '应命中的证据', '人工判分要点'),
        ('answered', 'Synthetic locator', 'Synthetic rule note'),
    ), encoding='utf-8')


def complete_draft():
    return SuiteDraft(
        annotator='Synthetic tester', date='2026-11-23',
        cases={number: CaseDraft(
            state='answer', points='Synthetic point A\nSynthetic point B\nSynthetic point C',
            sources=[SourceDraft(doc='SYN-DOC', heading='Section > Subsection')],
        ) for number in IDS},
    )


class AnnotationTests(unittest.TestCase):
    def test_reference_joins_original_question_and_judgment_by_id(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write_reference_docs(root)
            records = historical_reference(root, 'original')
            self.assertEqual(set(records), set(IDS))
            self.assertEqual(records['2']['question'], QUESTION)
            self.assertEqual(records['2']['guidance'], 'Synthetic rule note')
            self.assertEqual(historical_reference(root, 'expanded')['2']['guidance'], 'Reference note')

    def test_natural_language_is_preserved_and_compiled_with_existing_lint(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write_reference_docs(root)
            references = historical_reference(root, 'original')
            draft = complete_draft()
            draft.cases['1'].points = '1. Read only\n2、Keep 1.5 unchanged\n- Hand off if unclear'
            data, issues = compile_suite(draft, references)
            self.assertEqual(issues, [])
            rubrics, issues = load_rubrics(data)
            self.assertEqual(issues, [])
            self.assertEqual(len(rubrics), 9)
            self.assertEqual(rubrics[0].turns[0].user, QUESTION)
            self.assertEqual([point.text for point in rubrics[0].required_points],
                             ['Read only', 'Keep 1.5 unchanged', 'Hand off if unclear'])
            self.assertEqual([point.check for point in rubrics[0].required_points], ['manual'] * 3)
            self.assertEqual(rubrics[0].gold.locators[0].heading_path, ['Section', 'Subsection'])

    def test_missing_state_and_source_are_reported_without_private_text(self):
        draft = complete_draft()
        draft.cases['1'].state = None
        draft.cases['2'].sources = [SourceDraft(doc='INVALID PRIVATE SENTENCE')]
        data, issues = compile_suite(draft, {number: {'question': QUESTION} for number in IDS})
        self.assertIsNone(data)
        self.assertIn(('1', 'expected_state'), issues)
        self.assertIn(('2', 'gold.locators'), issues)
        self.assertNotIn('PRIVATE', str(issues))

    def test_clarification_and_missing_material_follow_owner_decisions(self):
        draft = complete_draft()
        draft.cases['1'] = CaseDraft(state='clarify', points='Synthetic question A\nQuestion B\nQuestion C', known='Known detail')
        draft.cases['2'] = CaseDraft(state='insufficient', points='Explain the gap\nRequest detail\nEscalate', missing='Synthetic fact')
        data, issues = compile_suite(draft, {number: {'question': QUESTION} for number in IDS})
        self.assertEqual(issues, [])
        rubrics, issues = load_rubrics(data)
        self.assertEqual(issues, [])
        self.assertEqual(rubrics[0].clarify.must_cover, ['Synthetic question A', 'Question B', 'Question C'])
        self.assertEqual(rubrics[0].clarify.must_not_ask, ['Known detail'])
        self.assertEqual(rubrics[1].insufficient.must_say_missing, ['Synthetic fact'])

    def test_explicit_keyword_groups_keep_the_owner_chosen_category(self):
        draft = complete_draft()
        references = {number: {'question': QUESTION} for number in IDS}
        draft.cases['1'].points = '判断：Synthetic detail【关键词：A、B；C】\nSecond point\nThird point'
        data, issues = compile_suite(draft, references)
        self.assertEqual(issues, [])
        rubrics, _ = load_rubrics(data)
        point = rubrics[0].required_points[0]
        self.assertEqual(point.kind, 'interpretation')
        self.assertEqual([group.any_of for group in point.all_of], [['A', 'B'], ['C']])
        draft.cases['1'].points = draft.cases['1'].points.removeprefix('判断：')
        self.assertIn(('1', 'required_points.0.kind'), compile_suite(draft, references)[1])

    def test_local_api_saves_draft_and_requires_an_explicit_backup_on_replace(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write_reference_docs(root)
            private = root / 'output'
            client = TestClient(create_app(private, source_root=root, token='test-token'), base_url='http://localhost')
            endpoint = '/api/original'
            headers = {'X-Annotation-Token': 'test-token'}
            payload = complete_draft().model_dump()
            self.assertEqual(client.get(endpoint).status_code, 403)
            self.assertEqual(client.post(f'{endpoint}/draft', json=payload, headers=headers).status_code, 200)
            self.assertEqual(client.get(endpoint, headers=headers).json()['draft'], payload)
            self.assertEqual(client.post(f'{endpoint}/validate', json=payload, headers=headers).json(), {'issues': []})
            path = private / 'original.yaml'
            self.assertFalse(path.exists())
            self.assertEqual(client.post(f'{endpoint}/export', json=payload, headers=headers).status_code, 200)
            first = path.read_bytes()
            payload['cases']['1']['points'] += '\nAn extra synthetic point'
            self.assertEqual(client.post(f'{endpoint}/export', json=payload, headers=headers).status_code, 409)
            self.assertEqual(path.read_bytes(), first)
            self.assertEqual(client.post(f'{endpoint}/export?replace=true', json=payload, headers=headers).status_code, 200)
            self.assertNotEqual(path.read_bytes(), first)
            self.assertEqual([p.read_bytes() for p in private.glob('original.backup-*.yaml')], [first])


if __name__ == '__main__':
    unittest.main()
