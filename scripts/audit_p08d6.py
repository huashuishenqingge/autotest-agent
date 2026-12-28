"""Verify the project acceptance receipt without the local repositories, Docker or a model."""
import json

from web.project_receipt import load_receipt, observation_notes


if __name__ == '__main__':
    receipt = load_receipt()
    summary = {k: receipt[k] for k in ('summary', 'recheck_summary')}
    summary['supplementary_comparisons'] = len(observation_notes(receipt))
    print(json.dumps(summary, indent=2))
