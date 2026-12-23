"""Run the LinkedIn watch on GitHub Actions without publishing profile data."""
import argparse
import base64
import json
import os
import subprocess
import sys
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

from .actions_runner import key_bytes


def run_watch(*args):
    return subprocess.run([sys.executable, '-m', 'pm_scraper.linkedin_watch', *args],
                          capture_output=True, text=True)


def run(scope, workspace, send):
    required = ['HARVEST_API_KEY', 'STATE_ENCRYPTION_KEY']
    if send:
        required += ['GMAIL_ADDRESS', 'GMAIL_APP_PASSWORD']
    missing = [key for key in required if not os.environ.get(key, '').strip()]
    if missing:
        print('Missing Actions secrets: ' + ', '.join(missing), file=sys.stderr)
        return 2

    cache = workspace / 'profiles.enc'
    config = workspace / 'people.json'
    workspace.mkdir(parents=True, exist_ok=True)
    cipher = Fernet(base64.urlsafe_b64encode(key_bytes(os.environ['STATE_ENCRYPTION_KEY'])))
    if cache.is_file():
        try:
            config.write_bytes(cipher.decrypt(cache.read_bytes()))
        except InvalidToken:
            print('The LinkedIn profile cache could not be opened. Delete its Actions cache entry.',
                  file=sys.stderr)
            return 2

    incomplete_discovery = False
    try:
        if not config.is_file():
            company_args = ['--company', 'Mindera', '--company', 'Bosch'] if scope == 'pilot' else []
            discovery = run_watch('discover', '--company-urls', 'config/linkedin-companies.json', *company_args)
            if discovery.returncode not in (0, 1):
                print('LinkedIn discovery failed before producing results.', file=sys.stderr)
                return 1
            result = json.loads(discovery.stdout)
            incomplete_discovery = discovery.returncode == 1
            print(f'Discovery returned {len(result["people"])} profiles. '
                  f'{sum(row["status"] != "searched" for row in result["coverage"])} companies need attention.')
            for row in result['coverage']:
                if row['status'] != 'searched':
                    print(f'Discovery incomplete for {row["company"]} ({row["status"]}).')
            if not result['people']:
                print('No profiles were available to scan.', file=sys.stderr)
                return 1
            config.write_text(discovery.stdout)
            if not incomplete_discovery:
                cache.write_bytes(cipher.encrypt(config.read_bytes()))

        delivery = ['--send-to', os.environ['GMAIL_ADDRESS']] if send else []
        scan = run_watch('scan', '--config', str(config), '--state',
                         str(workspace / 'deliveries.sqlite3'), *delivery)
        count = len(scan.stdout.splitlines())
        print(f'{count} new alerts sent.' if send else f'{count} matching posts in preview.')
        if scan.returncode:
            print('One or more LinkedIn profile scans did not finish.', file=sys.stderr)
        return int(bool(scan.returncode) or incomplete_discovery)
    finally:
        config.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--scope', choices=('pilot', 'all'), required=True)
    parser.add_argument('--workspace', type=Path, required=True)
    parser.add_argument('--send', action='store_true')
    args = parser.parse_args()
    return run(args.scope, args.workspace, args.send)


if __name__ == '__main__':
    raise SystemExit(main())
