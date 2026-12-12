import hashlib
import json
from pathlib import Path
import re
import xml.etree.ElementTree as ET

root = Path.cwd()
base = root / 'artifacts/r1.2'
current = {line.strip() for line in (base/'current-collection.txt').read_text().splitlines() if line.startswith('tests/') and '::' in line}
assert len(current) == 505
runs = ['acceptance-backend', 'affected-correction-1', 'restore-revocation-delta']
passed = set()
summary = []
for run in runs:
    counts = dict(passed=0, failed=0, skipped=0)
    for case in ET.parse(base/f'{run}.xml').getroot().iter('testcase'):
        node = case.get('classname').replace('.', '/') + '.py::' + case.get('name')
        status = 'failed' if any(case.find(t) is not None for t in ('failure','error')) else 'skipped' if case.find('skipped') is not None else 'passed'
        counts[status] += 1
        if status == 'passed': passed.add(node)
    summary.append(dict(run=run, **counts))
missing = sorted(current - passed)
assert not missing, missing
coverage = dict(current_cases=len(current), current_cases_with_executed_pass=len(current & passed), unresolved_cases=missing, runs=summary,
    obsolete_passed_ids_excluded=sorted(passed-current),
    accounting='Original full run FAILED and remains failed. Reuse unchanged passing cases, verify all failures in affected correction, include new case delta. Not a new all-green full-suite execution.')
(base/'current-case-coverage.json').write_text(json.dumps(coverage, indent=2)+'\n')

paths = sorted({p for directory in ('foundation','services','migrations') for p in (root/directory).rglob('*.py') if '__pycache__' not in p.parts})
paths += [root/f for f in ('requirements-phase1.txt','requirements-api.txt','requirements-persistence.txt','requirements-agent.txt','lab/scripts/fault_inject.py')]
hashes = {p.relative_to(root).as_posix():hashlib.sha256(p.read_bytes()).hexdigest() for p in paths}
(base/'host-image-source-hashes.json').write_text(json.dumps(hashes,sort_keys=True,indent=2)+'\n')
print(f'Coverage: {len(current & passed)}/{len(current)} current cases; {len(hashes)} source files hashed.')
