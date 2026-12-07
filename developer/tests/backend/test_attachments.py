"""Local path references: metadata-only creation and bounded on-demand reading."""
import json
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from backend.app.attachments import (AttachmentError, AttachmentRef, prepare_turn,
                                     resolve_attachments, validate_capabilities)


def file_adapter(supported=True):
    return SimpleNamespace(metadata=SimpleNamespace(supports_file_references=supported))


class ValidationTest(unittest.TestCase):
    def test_arbitrary_type_and_empty_file_accepted_without_reading_content(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 'archive.unknown'
            path.touch()
            with mock.patch.object(Path, 'read_bytes', side_effect=AssertionError('content read')), \
                    mock.patch.object(Path, 'read_text', side_effect=AssertionError('content read')):
                refs = resolve_attachments([{'path': str(path)}])
            self.assertEqual(refs[0].path, path.resolve())
            self.assertEqual(refs[0].size, 0)
            self.assertEqual(refs[0].media_type, 'application/octet-stream')
            self.assertNotIn('internal_path', refs[0].public_metadata())
            self.assertEqual(refs[0].metadata()['internal_path'], str(path.resolve()))

    def test_five_gib_file_only_records_metadata(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 'large.bin'
            path.touch()
            fake_stat = SimpleNamespace(st_size=5 * 1024 ** 3, st_mode=stat.S_IFREG)
            with mock.patch.object(Path, 'stat', return_value=fake_stat) as stat_call, \
                    mock.patch.object(Path, 'read_bytes', side_effect=AssertionError('content read')):
                refs = resolve_attachments([str(path)])
            self.assertEqual(refs[0].size, 5 * 1024 ** 3)
            self.assertTrue(stat_call.called)

    def test_rejects_relative_missing_directory_and_invalid_payloads(self):
        with tempfile.TemporaryDirectory() as root:
            cases = ['relative.txt', str(Path(root) / 'missing.bin'), root, {'name': 'old.txt'},
                     {'path': 42}, {'path': ''}, 'not-a-list']
            for value in cases:
                with self.subTest(value=value):
                    with self.assertRaises(AttachmentError):
                        resolve_attachments([value] if value != 'not-a-list' else value)

    def test_resolved_paths_are_deduplicated(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 'same.txt'
            path.touch()
            refs = resolve_attachments([str(path), {'path': str(path)}, str(Path(root) / '.' / 'same.txt')])
            self.assertEqual(len(refs), 1)


class DeliveryTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        path = Path(self.temp.name) / '需求.unknown'
        path.write_text('attachment-check-2026', encoding='utf-8')
        self.attachment = AttachmentRef('a', path.name, 'application/octet-stream', path.stat().st_size, path)

    def tearDown(self):
        self.temp.cleanup()

    def test_reference_prompt_contains_path_and_bounded_read_instruction_not_content(self):
        prompt, native = prepare_turn('任务', (self.attachment,), file_adapter())
        self.assertEqual(native, ())
        self.assertIn(json.dumps(str(self.attachment.path), ensure_ascii=False), prompt)
        self.assertIn('分块或限定范围读取', prompt)
        self.assertNotIn('attachment-check-2026', prompt)

    def test_capability_guard_rejects_http_adapter_before_delivery(self):
        with self.assertRaises(AttachmentError) as denied:
            prepare_turn('任务', (self.attachment,), file_adapter(False))
        self.assertEqual(denied.exception.status_code, 415)
        with self.assertRaises(AttachmentError):
            validate_capabilities((self.attachment,), [file_adapter(), file_adapter(False)])
        validate_capabilities((self.attachment,), [file_adapter(), file_adapter()])

    def test_missing_reference_is_rejected_before_turn(self):
        self.attachment.path.unlink()
        with self.assertRaises(AttachmentError):
            prepare_turn('任务', (self.attachment,), file_adapter())


if __name__ == '__main__':
    unittest.main()
