"""Verify that GitHub received a Xetra holdout plan before its test window."""
import argparse
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path
import re
from zoneinfo import ZoneInfo

from .research import EVALUATION_VERSION, XETRA_PILOT_SCOPE, timestamp
from .transport import read_url

API_HOST = 'api.github.com'
WORKFLOW = '.github/workflows/investment-backtest.yml'
TITLE = 'Freeze Xetra holdout '
LISBON = ZoneInfo('Europe/Lisbon')


def plan_digest(plan):
    material = {'dataset_scope': XETRA_PILOT_SCOPE, 'evaluation_version': EVALUATION_VERSION, 'plan': plan}
    payload = json.dumps(material, sort_keys=True, separators=(',', ':'), default=str, allow_nan=False).encode()
    return sha256(payload).hexdigest()


def verify_registration(repo, run_id, token, result):
    if not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', repo) or not re.fullmatch(r'[1-9]\d*', run_id):
        raise ValueError('A GitHub registration run is required')
    source = f'https://{API_HOST}/repos/{repo}/actions/runs/{run_id}'
    headers = {'Authorization': f'Bearer {token}', 'Accept': 'application/vnd.github+json'}
    run = json.loads(read_url(source, hosts={API_HOST}, limit=150_000, headers=headers))
    plan_sha = result['holdout_plan_sha256']
    received = timestamp(run['created_at'])
    test_start = datetime.combine(date.fromisoformat(result['test_start']), time.min, LISBON)
    research_through = (datetime.combine(date.fromisoformat(result['research_through']), time.min, timezone.utc)
                        + timedelta(days=1))
    if (str(run['id']) != run_id or run['path'] != WORKFLOW or run['event'] != 'workflow_dispatch'
            or run['head_branch'] != 'main' or run['conclusion'] != 'success'
            or run['display_title'] != TITLE + plan_sha or not research_through <= received < test_start):
        raise ValueError('No matching holdout plan was registered before the test window')
    jobs = json.loads(read_url(source + '/jobs?per_page=20', hosts={API_HOST}, limit=150_000, headers=headers))
    if not any(job['name'] == 'register' and job['conclusion'] == 'success' for job in jobs['jobs']):
        raise ValueError('The holdout registration job did not run successfully')
    return {'run_id': run_id, 'plan_sha256': plan_sha, 'registered_at': received.isoformat(),
            'source': f'https://github.com/{repo}/actions/runs/{run_id}'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('plan', type=Path, help='Private JSON containing just the holdout_plan object')
    args = parser.parse_args()
    print(plan_digest(json.loads(args.plan.read_bytes(), parse_float=Decimal)))


if __name__ == '__main__':
    main()
