"""Fingerprint the US holdout plan, implementation, and encrypted inputs."""

import argparse
from hashlib import file_digest
from pathlib import Path
import re

from .research import research_digest
from .us_weekly_plan import load_plan


INPUT_ROLES = frozenset({'prices', 'listings', 'corporate', 'execution', 'settlements', 'eligibility', 'fx'})


def describe_holdout(plan, revision: str, inputs: dict[str, list[Path]]) -> dict:
    if not re.fullmatch(r'[0-9a-f]{40}', revision) or set(inputs) != INPUT_ROLES:
        raise ValueError('US holdout must pin its code and all evidence categories')
    records = {}
    for role, files in sorted(inputs.items()):
        if not files:
            raise ValueError('Required US holdout evidence is missing')
        items = []
        seen = set()
        for path in sorted(files, key=lambda file: file.name):
            if (not path.is_file() or path.suffix != '.enc' or path.name in seen
                    or not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}', path.name)):
                raise ValueError('US holdout inputs must be unique encrypted packet files')
            seen.add(path.name)
            with path.open('rb') as stream:
                digest = file_digest(stream, 'sha256').hexdigest()
            items.append({'file': path.name, 'sha256': digest})
        records[role] = items
    return {'version': plan.config['version'], 'plan_sha256': plan.digest, 'revision': revision, 'inputs': records}


def verify_lock(expected: str, plan, revision: str, inputs: dict[str, list[Path]]) -> None:
    actual = research_digest(describe_holdout(plan, revision, inputs))
    if actual != expected:
        raise ValueError('US holdout inputs or scoring code differ from the frozen fingerprint')


def main() -> int:
    parser = argparse.ArgumentParser(description='Register the US weekly reversal plan without scoring it')
    parser.add_argument('--plan', type=Path, required=True)
    parser.add_argument('--expected', required=True)
    args = parser.parse_args()
    try:
        plan = load_plan(args.plan)
        if plan.digest != args.expected:
            raise ValueError('US plan does not match the requested fingerprint')
    except (ArithmeticError, KeyError, OSError, TypeError, ValueError):
        print('Could not register the US research plan.')
        return 1
    print(f'Registered {plan.config["version"]} with SHA-256 {plan.digest}.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
