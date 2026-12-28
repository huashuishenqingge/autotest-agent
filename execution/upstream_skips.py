"""P08's reviewed optional pytest nodes. No general skip-by-message or count rule."""
from collections import Counter
import hashlib
import json
import re

# Frozen P08 image. Each entry binds the original Python test files (path, SHA)
# to the whole multiset of (class, test, result type, reason) seen at baseline.
# See specs/P08D-1-必测项跳过判定.md for the input receipts and review procedure.
_IMAGE = 'sha256:1756fbdd32c39afbdc437e6595f5b69e71128c75de260e02aaae73f709506dcf'
_ADMISSION_IMAGE = 'sha256:7227650ec06570ea9a532bfb669d0888a4a92f7f179d2d442878f353b27ecd66'
_MARKUPSAFE = '078a1394dd0f37fb489699fb3ef11c17b31dd8e8f3e897b782260355b7f54264'
_BASELINES = {
    # Click
    '4f9a25c961ca01f95be4850855962350b36d1b5dae7d684bf86e2881bcea09ae':
        '06daf8d9eea97b95de78311470e4e3b9af3fb598fd406a6b264eef99b7872a93',
    # python-dateutil
    'a6f7b4944262f13edcea1c6a066102e332fcbf74f8bcf6a969beea5047485dcc':
        'f1974972df477a245dad4174a0e9eb1aeff1314acc81c7234dfd3a01b4e8d633',
    _MARKUPSAFE: 'a328645fbfe013372e2c6472b4bfb6aa950a105966d4c63edca01507cefe750a',
}
_EXTRA = ('tests/generated/', 'tests/p08_holdout/')


def _fingerprint(rows):
    return hashlib.sha256(json.dumps(sorted(rows), separators=(',', ':')).encode()).hexdigest()


def reviewed_skips(root, image_id, manifest, test_targets):
    """Only called for a nonempty set of skipped nodes from a bounded report."""
    # P08A used the older worker only for full upstream admission. Its
    # targeted reports do not give reliable node identities.
    if image_id == _ADMISSION_IMAGE:
        if test_targets or any(path.startswith(_EXTRA) for path, _ in manifest):
            return False
    elif image_id != _IMAGE:
        return False
    inventory = _fingerprint((path, sha) for path, sha in manifest
                             if path.startswith('tests/') and path.endswith('.py') and not path.startswith(_EXTRA))
    if inventory not in _BASELINES:
        return False

    # Targeted collection stages still stage the complete original inventory.
    targets = set(test_targets)
    extras = {p.removesuffix('.py').replace('/', '.') for p, _ in manifest
              if p.startswith(_EXTRA) and p.endswith('.py') and (not targets or p in targets)}
    only_extra = bool(targets) and all(p.startswith(_EXTRA) for p in targets)
    baseline = []
    executed, required = Counter(), Counter()
    for case in root.iter('testcase'):
        cls, name = case.get('classname', ''), case.get('name', '')
        skip = case.find('skipped')
        if skip is None:
            if case.find('error') is None:
                executed[cls, name] += 1
            continue
        kind, reason = skip.get('type', ''), skip.get('message', '')
        if cls not in extras:
            baseline.append((cls, name, kind, reason))
            continue
        # MarkupSafe's autouse fixture parametrizes every added test twice.
        # Each unavailable C branch must have its own executed Python sibling.
        if (inventory != _MARKUPSAFE or kind != 'pytest.skip' or reason != 'speedups unavailable'
                or not re.fullmatch(r'[^\[]+\[None(?:-.*)?\]', name)):
            return False
        required[cls, name.replace('[None', '[markupsafe._native', 1)] += 1

    if only_extra:
        if baseline:
            return False
    elif _fingerprint(baseline) != _BASELINES[inventory]:
        return False
    return required <= executed and extras <= {cls for cls, _ in executed}
