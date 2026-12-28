"""Render an offline, read-only evidence browser with separate human review exports."""
import argparse
import base64
import hashlib
import json
from pathlib import Path

from evaluation.quality_receipts import check_population
from evaluation.quality_review import REVIEW_SCHEMA, assessed_queue, human_summary, source
from repair.fixtures import PROJECT_ROOT
from scripts.collect_p08d5 import OBSERVATIONS
from web.experiments import dataset

TEMPLATE = Path(__file__).with_name('p08d5-review.template.html')
PAGE = PROJECT_ROOT / 'evidence/p08d5-review.html'


def render(queue):
    body = TEMPLATE.read_text(encoding='utf-8')
    code = body.split('<script>')[1].split('</script>')[0]
    digest = base64.b64encode(hashlib.sha256(code.encode()).digest()).decode()
    payload = json.dumps({'schema': REVIEW_SCHEMA, 'source': source(queue), 'queue': queue},
                         ensure_ascii=False, separators=(',', ':'), sort_keys=True)
    # Keep every generated test and JUnit excerpt inert even if they contain closing tags.
    payload = payload.replace('&', r'\u0026').replace('<', r'\u003c').replace('>', r'\u003e')
    return body.replace('__SCRIPT_HASH__', digest).replace('__PAYLOAD__', payload)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--write', action='store_true', help='Create the packaged offline page once')
    parser.add_argument('--reviews', nargs='+', type=Path, default=[], help='One or more human JSON exports')
    args = parser.parse_args()
    data = dataset()
    evidence = json.loads(OBSERVATIONS.read_bytes())
    check_population(data, evidence)
    queue = assessed_queue(data, evidence)
    html = render(queue)
    if args.write:
        with PAGE.open('x', encoding='utf-8', newline='\n') as stream:
            stream.write(html)
    elif PAGE.read_text(encoding='utf-8') != html:
        raise ValueError('Offline page differs from the audited review queue')
    result = human_summary(queue, [json.loads(p.read_bytes()) for p in args.reviews])
    if args.reviews:
        print(json.dumps(result, indent=2))
    else:
        print('Offline review page checked:', {k: v['eligible'] for k, v in result.items()})


if __name__ == '__main__':
    main()
