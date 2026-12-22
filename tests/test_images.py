# SPDX-License-Identifier: GPL-3.0-or-later
import hashlib
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import call, patch

from tools.helpers import images


class ImageUpdateTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.args = SimpleNamespace(images_path=temp.name)
        self.settings = {}
        self.builds = {}
        for kind in ('system', 'vendor'):
            self.settings[kind + '_ota'] = kind + '.json'
            self.settings[kind + '_datetime'] = '1'
            archive = self.root / (kind + '.zip')
            with zipfile.ZipFile(archive, 'w') as z:
                z.writestr(kind + '.img', kind)
            self.builds[kind] = {
                'datetime': 2, 'filename': archive.name,
                'url': 'https://example.org/' + archive.name,
                'id': hashlib.sha256(archive.read_bytes()).hexdigest(),
            }
        self.mock('tools.config.load').return_value = {'waydroid': self.settings}
        self.save = self.mock('tools.config.save')
        self.cleanup = self.mock('tools.helpers.images.remove_overlay')
        self.retrieve = self.mock('tools.helpers.http.retrieve')
        self.download = self.mock('tools.helpers.http.download')
        self.download.side_effect = lambda args, url, filename, cache: self.root / filename

    def mock(self, name):
        patcher = patch(name)
        self.addCleanup(patcher.stop)
        return patcher.start()

    @staticmethod
    def manifest(*entries):
        return 200, json.dumps({'response': entries}).encode()

    def test_bad_vendor_metadata_leaves_system_untouched(self):
        vendor = self.builds['vendor']
        cases = [
            ((503, b''), '503'),
            ((200, b'<html>'), 'JSON'),
            ((200, b'{}'), 'response'),
            ((200, b'{"response": {}}'), 'response'),
            (self.manifest(), 'No images'),
            (self.manifest(None), 'entry'),
            (self.manifest({}), 'datetime'),
            (self.manifest(dict(vendor, datetime=True)), 'datetime'),
            (self.manifest(dict(vendor, url=None)), 'url'),
            (self.manifest(dict(vendor, filename='')), 'filename'),
            (self.manifest(dict(vendor, id='invalid')), 'id'),
        ]
        for response, message in cases:
            with self.subTest(response=response):
                self.retrieve.side_effect = [self.manifest(self.builds['system']), response]
                with self.assertRaisesRegex(ValueError, message) as error:
                    images.get(self.args)
                self.assertIn('vendor', str(error.exception))
                self.download.assert_not_called()
                self.save.assert_not_called()
                self.cleanup.assert_not_called()
                self.assertFalse((self.root / 'system.img').exists())
                self.assertEqual(self.settings['system_datetime'], '1')

    def test_first_newer_build_and_current_vendor(self):
        system = self.builds['system']
        self.retrieve.side_effect = [
            self.manifest({'datetime': 1}, system, dict(system, datetime=3)),
            self.manifest({'datetime': 1}),
        ]
        images.get(self.args)
        self.download.assert_called_once_with(self.args, system['url'], 'system.zip', cache=False)
        self.assertEqual((self.root / 'system.img').read_text(), 'system')
        self.assertEqual(self.settings['system_datetime'], '2')
        self.assertEqual(self.settings['vendor_datetime'], '1')
        self.cleanup.assert_called_once_with(self.args)

    def test_both_channels_update(self):
        self.retrieve.side_effect = [self.manifest(self.builds[k]) for k in ('system', 'vendor')]
        images.get(self.args)
        self.assertEqual(self.retrieve.call_args_list, [call('system.json'), call('vendor.json')])
        self.assertEqual(self.save.call_count, 2)
        for kind in ('system', 'vendor'):
            self.assertEqual((self.root / (kind + '.img')).read_text(), kind)
            self.assertFalse((self.root / (kind + '.zip')).exists())
            self.assertEqual(self.settings[kind + '_datetime'], '2')
