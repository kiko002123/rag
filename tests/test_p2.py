import contextlib
import io
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml
from docx import Document

from scripts.p2_fixtures import PNG, make_fixtures
from src.kb import cli
from src.kb.connectors.local_folder import LocalFolder
from src.kb.connectors.policy import SourcePolicy
from src.kb.parsing.word import parse_word


ROOT = Path(__file__).resolve().parents[1]
EXPECTED = ROOT / "fixtures" / "synthetic" / "p2" / "解析预期.json"


def simple_word(path, text, *, title="处理步骤"):
    doc = Document()
    doc.add_heading(title, 1)
    doc.add_paragraph(text)
    doc.save(path)


class P2Tests(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.root = Path(workspace.name)
        self.docs = self.root / "docs"
        self.docs.mkdir()
        self.policy_path = self.root / "sources.yaml"
        self.state = self.root / "test.sqlite3"
        self.policy = {
            "id": "synthetic-p2", "type": "local_folder", "path": str(self.docs),
            "permission_mode": "all_visible", "confirmed_by": "Synthetic owner",
            "doc_type": "case", "release_gate": "allow_unknown",
        }
        self.write_policy()

    def write_policy(self, *other):
        self.policy_path.write_text(yaml.safe_dump({"sources": [self.policy, *other]}), encoding="utf-8")

    def run_command(self, *args):
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            code = cli.main(list(map(str, args)))
        return code, json.loads(stdout.getvalue())

    def preview(self):
        return self.run_command("sync", "--sources", self.policy_path, "--source", "synthetic-p2", "--dry-run")

    def synchronize(self, approval=None):
        args = ["sync", "--sources", self.policy_path, "--source", "synthetic-p2", "--test-state", self.state]
        if approval:
            args += ["--approve", approval]
        return self.run_command(*args)

    def search(self, query):
        code, data = self.run_command(
            "search", "--test-state", self.state, "--source", "synthetic-p2", "--query", query,
        )
        self.assertEqual(code, 0)
        return data["hits"]

    def test_five_word_golden_reports(self):
        make_fixtures(self.docs)
        cases = json.loads(EXPECTED.read_bytes())
        source = SourcePolicy.model_validate(self.policy)
        connector = LocalFolder()
        refs = connector.list_documents(source)
        self.assertEqual(len(refs), 5)
        for ref in refs:
            with self.subTest(document=ref.external_id):
                doc = parse_word(connector.fetch(ref))
                self.assertEqual(doc.report.structure(), cases[ref.external_id])
                if ref.external_id.startswith("02"):
                    self.assertEqual([b.list_level for b in doc.blocks], [0, 1])
                if ref.external_id.startswith("03"):
                    self.assertEqual(doc.release_status, "published")
                    self.assertEqual(doc.metadata["document_number"], "SYN-P2-003")
                    self.assertTrue(all("SYN-P2-003" not in block.text for block in doc.blocks))
                if ref.external_id.startswith("04"):
                    self.assertTrue(doc.images[0].content.startswith(b"\x89PNG"))
                if ref.external_id.startswith("05"):
                    self.assertEqual(doc.report.unrecognized_headings, [4])

    def test_dry_run_sync_repeat_version_and_withdrawal(self):
        word = self.docs / "switch.docx"
        simple_word(word, "Amber relay requires inspection.")
        status, preview = self.preview()
        self.assertEqual((status, preview["counts"]["documents"], preview["counts"]["estimated_blocks"]), (0, 1, 1))
        self.assertFalse(self.state.exists())
        self.assertEqual(self.synchronize()[0], 2)
        self.assertFalse(self.state.exists())

        status, initial = self.synchronize(preview["approval_id"])
        self.assertEqual((status, initial["sync"]["created"]), (0, 1))
        original = self.search("Amber")
        self.assertEqual(len(original), 1)
        status, repeat = self.synchronize()
        self.assertEqual((status, repeat["sync"]["unchanged"]), (0, 1))
        self.assertEqual(self.search("Amber"), original)

        simple_word(word, "Cobalt relay requires inspection.")
        status, changed = self.synchronize()
        self.assertEqual((status, changed["sync"]["updated"]), (0, 1))
        self.assertEqual(self.search("Amber"), [])
        changed_hits = self.search("Cobalt")
        self.assertEqual(changed_hits[0]["chunk_id"], original[0]["chunk_id"])
        self.assertEqual(changed_hits[0]["version"], 2)
        with contextlib.closing(sqlite3.connect(self.state)) as db:
            self.assertEqual({row[0] for row in db.execute("SELECT status FROM versions")}, {"active", "superseded"})
        word.unlink()
        status, removed = self.synchronize()
        self.assertEqual((status, removed["sync"]["withdrawn"]), (0, 1))
        self.assertEqual(self.search("Cobalt"), [])
        with contextlib.closing(sqlite3.connect(self.state)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM blocks").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM tombstones").fetchone()[0], 2)

    def test_restricted_source_blocks_before_parsing_and_exclusion_allows_preview(self):
        restricted = self.docs / "restricted"
        restricted.mkdir()
        simple_word(restricted / "private.docx", "not approved for this audience")
        self.policy["restricted"] = ["restricted/*"]
        self.write_policy()
        with patch.object(LocalFolder, "fetch", side_effect=AssertionError("read restricted file")):
            status, result = self.preview()
        self.assertEqual((status, result["status"], result["counts"]["restricted"]), (2, "blocked", 1))
        self.assertIsNone(result["approval_id"])
        self.policy["exclude"] = ["restricted/*"]
        self.write_policy()
        status, result = self.preview()
        self.assertEqual((status, result["counts"]["excluded"]), (0, 1))

    def test_missing_attestation_blocks_sync_and_dry_run_does_not_publish(self):
        simple_word(self.docs / "report.docx", "Ordinary synthetic text")
        self.policy["confirmed_by"] = None
        self.write_policy()
        status, result = self.preview()
        self.assertEqual(status, 0)
        self.assertIsNone(result["approval_id"])
        self.assertEqual(self.synchronize()[0], 2)
        self.assertFalse(self.state.exists())

    def test_sensitive_and_low_confidence_documents_never_supply_search_hits(self):
        simple_word(self.docs / "known.docx", "Pressure alarm at 192.0.2.11.")
        simple_word(self.docs / "password.docx", "password: fake-secret-value")
        simple_word(self.docs / "low.docx", "A hidden vibration.", title="四、奇怪的小节")
        word = Document(self.docs / "low.docx")
        word.paragraphs[0].style = "Normal"
        word.save(self.docs / "low.docx")
        self.policy["redaction"] = "mask_known"
        self.write_policy()
        status, preview = self.preview()
        self.assertEqual(status, 0)
        self.assertEqual(preview["counts"]["quarantined"], 2)
        raw_report = json.dumps(preview, ensure_ascii=False)
        self.assertNotIn("fake-secret-value", raw_report)
        self.assertNotIn("192.0.2.11", raw_report)
        self.assertNotIn("奇怪的小节", raw_report)
        self.assertEqual(self.synchronize(preview["approval_id"])[0], 0)
        self.assertEqual(len(self.search("Pressure")), 1)
        self.assertEqual(self.search("192.0.2.11"), [])
        self.assertEqual(self.search("fake-secret-value"), [])
        self.assertEqual(self.search("hidden vibration"), [])

    def test_duplicate_legacy_basename_is_never_mapped_arbitrarily(self):
        legacy = self.root / "legacy.json"
        legacy.write_text('["switch.docx"]', encoding="utf-8")
        mapping = self.root / "mapping.json"
        folder = self.docs / "branch"
        folder.mkdir()
        simple_word(folder / "switch.docx", "Option A")
        args = ("migrate-legacy", "--sources", self.policy_path, "--legacy-names", legacy, "--output", mapping)
        status, result = self.run_command(*args)
        self.assertEqual((status, result["mapped"]), (0, 1))
        self.assertEqual(json.loads(mapping.read_bytes())["mappings"][0]["external_id"], "branch/switch.docx")
        mapping.unlink()
        simple_word(self.docs / "switch.docx", "Option B")
        status, result = self.run_command(*args)
        self.assertEqual((status, result["ambiguous"]), (2, 1))
        self.assertFalse(mapping.exists())

    def test_registered_connector_contract(self):
        status, result = self.run_command("connector", "test", "local_folder")
        self.assertEqual((status, result["status"]), (0, "passed"))
        self.assertGreaterEqual(len(result["checks"]), 6)

    def test_near_duplicates_and_policy_changes_require_recheck(self):
        phrase = "Confirm the control module is powered, check the lower wiring and inspect the blue status light."
        simple_word(self.docs / "first.docx", phrase)
        _, initial = self.preview()
        simple_word(self.docs / "second.docx", phrase + " Repeat.")
        self.assertEqual(self.synchronize(initial["approval_id"])[0], 2)
        self.assertFalse(self.state.exists())
        _, updated = self.preview()
        self.assertEqual(updated["counts"]["near_duplicates"], 2)
        self.assertEqual(updated["counts"]["estimated_blocks"], 0)
        self.assertEqual(self.synchronize(updated["approval_id"])[0], 0)
        self.assertEqual(self.search("control module"), [])
        self.policy["exclude"] = ["second.docx"]
        self.write_policy()
        self.assertEqual(self.synchronize()[1]["reason"], "source_approval_required")
        _, review = self.preview()
        self.assertEqual(self.synchronize(review["approval_id"])[0], 0)
        self.assertEqual(len(self.search("control module")), 1)

    def test_revoked_visibility_suspends_previously_published_documents(self):
        simple_word(self.docs / "private.docx", "Safety relay")
        _, preview = self.preview()
        self.assertEqual(self.synchronize(preview["approval_id"])[0], 0)
        self.assertEqual(len(self.search("Safety relay")), 1)
        self.policy["restricted"] = ["private.docx"]
        self.write_policy()
        self.assertEqual(self.synchronize()[0], 2)
        self.assertEqual(self.search("Safety relay"), [])

    def test_release_placeholder_uses_source_gate_and_images_are_locally_extractable(self):
        make_fixtures(self.docs)
        advertised = self.docs / "03-属性和表格.docx"
        document = Document(advertised)
        document.tables[0].cell(1, 1).text = "已发布/待发布"
        document.save(advertised)
        _, report = self.preview()
        index = {entry["document_id"]: entry for entry in report["documents"]}
        ids = {ref.external_id: ref.document_id for ref in LocalFolder().list_documents(SourcePolicy.model_validate(self.policy))}
        advertised_report = index[ids[advertised.name]]
        self.assertEqual(advertised_report["release_status"], "unknown")
        self.assertTrue(advertised_report["eligible"])
        self.assertEqual(advertised_report["release_placeholder_positions"], [2])
        pic_id = ids["04-嵌入图片.docx"]
        self.assertEqual(index[pic_id]["image_status"], {"embedded": 1, "unresolved": 0, "pending_review": 1})
        images = self.root / "media"
        status, result = self.run_command("extract-media", "--sources", self.policy_path, "--source", "synthetic-p2",
                                          "--document-id", pic_id, "--test-output", images)
        self.assertEqual((status, result["images"]), (0, 1))
        actual = next(images.glob("*.png"))
        self.assertEqual(actual.read_bytes(), PNG)
        self.policy["release_gate"] = "published_only"
        self.write_policy()
        _, report = self.preview()
        self.assertEqual(report["counts"]["eligible"], 0)

    def test_preview_samples_twenty_across_multiple_directories(self):
        first = self.docs / "seed.docx"
        simple_word(first, "Synthetic review sample")
        contents = first.read_bytes()
        for directory, count in (("large", 22), ("small", 1)):
            folder = self.docs / directory
            folder.mkdir()
            for index in range(count):
                (folder / f"item-{index}.docx").write_bytes(contents)
        code, report = self.preview()
        self.assertEqual(code, 0)
        self.assertTrue(report["sampled"])
        self.assertEqual((report["counts"]["documents"], report["counts"]["inspected"]), (24, 20))
        ids = {ref.external_id: ref.document_id for ref in LocalFolder().list_documents(SourcePolicy.model_validate(self.policy))}
        self.assertIn(ids["small/item-0.docx"], {item["document_id"] for item in report["documents"]})
        self.assertEqual(self.preview()[1], report)

    def test_wizard_writes_one_source_policy_without_overwriting(self):
        output = self.root / "wizard.yaml"
        answers = ["synthetic-wizard", str(self.docs), "", "", "", "manual", "published_only", "", "Synthetic owner"]
        with patch("builtins.input", side_effect=answers):
            code, result = self.run_command("sources", "add", "--output", output)
        self.assertEqual((code, result["visibility_confirmed"]), (0, True))
        source = yaml.safe_load(output.read_bytes())["sources"][0]
        self.assertEqual((source["permission_mode"], source["release_gate"]), ("all_visible", "published_only"))
        with patch("builtins.input", side_effect=answers):
            self.assertEqual(self.run_command("sources", "add", "--output", output)[1]["reason"], "output_exists")

    def test_corrupt_docx_is_quarantined_without_blocking_another_document(self):
        (self.docs / "bad.docx").write_bytes(b"invalid word package")
        simple_word(self.docs / "valid.docx", "A working synthetic relay")
        _, review = self.preview()
        self.assertEqual(review["quality"]["parse_success"], {"count": 1, "total": 2})
        self.assertTrue(any(item["issues"] == ["word_parse_failed"] for item in review["documents"]))
        self.assertEqual(self.synchronize(review["approval_id"])[1]["sync"]["active_blocks"], 1)

    def test_interrupted_publish_rolls_back_and_can_be_retried(self):
        first, second = (self.docs / name for name in ("first.docx", "second.docx"))
        simple_word(first, "Inspect the turquoise relay.")
        _, review = self.preview()
        self.assertEqual(self.synchronize(review["approval_id"])[0], 0)
        old = self.search("turquoise relay")
        self.assertEqual(len(old), 1)
        simple_word(first, "Inspect the amber gateway.")
        simple_word(second, "Power is stable at the laboratory bench.")
        with contextlib.closing(sqlite3.connect(self.state)) as db, db:
            db.execute("CREATE TRIGGER injected_failure BEFORE INSERT ON blocks "
                       "WHEN new.text LIKE '%laboratory%' BEGIN SELECT raise(ABORT, 'injected'); END")
        self.assertEqual(self.synchronize()[0], 2)
        self.assertEqual(self.search("turquoise relay"), old)
        self.assertEqual(self.search("amber gateway"), [])
        with contextlib.closing(sqlite3.connect(self.state)) as db, db:
            db.execute("DROP TRIGGER injected_failure")
        self.assertEqual(self.synchronize()[1]["sync"]["active_blocks"], 2)
        self.assertEqual(self.search("turquoise relay"), [])
        self.assertEqual(len(self.search("amber gateway")), 1)


if __name__ == "__main__":
    unittest.main()
