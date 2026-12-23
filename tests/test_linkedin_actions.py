import base64
import contextlib
import io
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pm_scraper.linkedin_actions import run


class LinkedInActionsTests(unittest.TestCase):
    def test_preview_caches_discovery_and_scheduled_run_reuses_it(self):
        env = {
            'HARVEST_API_KEY': 'fixture',
            'STATE_ENCRYPTION_KEY': base64.b64encode(b'a' * 32).decode(),
            'GMAIL_ADDRESS': 'fixture@example.com',
            'GMAIL_APP_PASSWORD': 'fixture',
        }
        profile = {'people': [{'name': 'Fixture Recruiter'}], 'coverage': [{'status': 'searched'}]}
        with (tempfile.TemporaryDirectory() as temp,
              patch.dict(os.environ, env, clear=True),
              contextlib.redirect_stdout(io.StringIO()) as output,
              patch('pm_scraper.linkedin_actions.run_watch') as watch):
            workspace = Path(temp)
            watch.side_effect = [
                subprocess.CompletedProcess([], 0, json.dumps(profile)),
                subprocess.CompletedProcess([], 0, 'Fixture Recruiter private preview\n'),
                subprocess.CompletedProcess([], 0, 'Alert sent\n'),
            ]
            self.assertEqual(run('pilot', workspace, False), 0)
            self.assertEqual(run('pilot', workspace, True), 0)
            self.assertEqual(watch.call_count, 3)
            self.assertIn('--company', watch.call_args_list[0].args)
            self.assertNotIn('--send-to', watch.call_args_list[1].args)
            self.assertEqual(watch.call_args_list[2].args[-2:], ('--send-to', 'fixture@example.com'))
            self.assertFalse((workspace / 'people.json').exists())
            self.assertNotIn(b'Fixture Recruiter', (workspace / 'profiles.enc').read_bytes())
            self.assertNotIn('Fixture Recruiter', output.getvalue())

    def test_missing_secret_stops_before_discovery(self):
        with (tempfile.TemporaryDirectory() as temp,
              patch.dict(os.environ, {}, clear=True),
              contextlib.redirect_stderr(io.StringIO()) as output,
              patch('pm_scraper.linkedin_actions.run_watch') as watch):
            self.assertEqual(run('pilot', Path(temp), False), 2)
            watch.assert_not_called()
            self.assertIn('HARVEST_API_KEY', output.getvalue())
