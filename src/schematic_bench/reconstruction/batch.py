"""Evaluate every reconstruction against its exact same-name reference."""

from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import asdict
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import time

from .runner import EvaluationConfig, evaluate
from .input_version import INPUT_POLICY
from .scoring import POLICY


def discover(candidates: Path, references: Path, output: Path):
    jobs = []
    for path in sorted(candidates.rglob('*.kicad_sch')):
        relative = path.relative_to(candidates)
        group = relative.parent.as_posix() if relative.parent != Path('.') else 'root'
        sample = path.stem.split('__', 1)[0]
        folder = output / group / sample
        if any(j['output'] == str(folder) for j in jobs):
            folder = output / group / (sample + '-' + hashlib.sha256(relative.as_posix().encode()).hexdigest()[:8])
        reference = references / path.name
        image = reference.with_suffix('.png')
        jobs.append({'group': group, 'sample': sample, 'name': path.stem, 'relative_candidate': relative.as_posix(),
                     'candidate': str(path), 'reference': str(reference), 'source_image': str(image) if image.is_file() else None,
                     'reference_found': reference.is_file(), 'output': str(folder)})
    return jobs


def _run_job(job, cli, config):
    import cv2
    cv2.setNumThreads(1)
    started = time.monotonic()
    report = evaluate(Path(job['candidate']), Path(job['reference']), Path(job['output']), Path(cli),
                      source_image=Path(job['source_image']) if job['source_image'] else None,
                      config=EvaluationConfig(**config),allow_missing_candidate_version=job.get('allow_missing_candidate_version',False))
    unchanged = True
    for item in report.get('inputs', {}).values():
        files = [item] + [item[key] for key in ('project', 'version_evidence') if key in item]
        for record in files:
            with Path(record['path']).open('rb') as stream:
                unchanged &= hashlib.file_digest(stream, 'sha256').hexdigest() == record['sha256']
    return {**job, 'status': report['status'], 'passed': report['passed'], 'score': report['diagnostic_score'],
            'failed_checks': [key for key, check in report['checks'].items() if not check['passed']],
            'score_breakdown': report.get('score_breakdown', {}), 'inputs_unchanged': bool(unchanged),
            'duration_seconds': round(time.monotonic() - started, 2), 'report': str(Path(job['output']) / 'report.html')}


def evaluate_directory(candidates: Path, references: Path, output: Path, cli: Path, *, config=None, workers=2):
    candidates, references, output, cli = (Path(p).resolve() for p in (candidates, references, output, cli))
    if not candidates.is_dir() or not references.is_dir():
        raise ValueError('Candidate and reference directories must exist')
    if not 1 <= workers <= 4:
        raise ValueError('workers must be between 1 and 4')
    output.mkdir(parents=True, exist_ok=True)
    jobs = discover(candidates, references, output)
    if not jobs:
        raise ValueError('No .kicad_sch reconstructions found')
    settings = asdict(config or EvaluationConfig())
    from .scoring import scoring_description
    freeze={'description':scoring_description(),'frozen_before_candidate_comparison':True,
            'input_policy': INPUT_POLICY,
            'source_sha256':{name:hashlib.sha256(Path(__file__).with_name(name).read_bytes()).hexdigest() for name in ('scoring.py','local_shapes.py','runner.py','input_version.py','document.py','observable.py','compare.py')}}
    freeze_path=output/'scoring-freeze.json'
    if not freeze_path.is_file():freeze_path.write_text(json.dumps(freeze,ensure_ascii=False,indent=2),encoding='utf8')
    else:
        existing=json.loads(freeze_path.read_text(encoding='utf8'))
        if existing.get('input_policy')!=INPUT_POLICY or existing['description']!=freeze['description'] or existing['source_sha256']!=freeze['source_sha256']:
            raise ValueError('Frozen scoring implementation differs; use a new output directory')
    manifest = {'created_at_utc': datetime.now(timezone.utc).isoformat(), 'policy': POLICY,
                'input_policy': INPUT_POLICY,
                'candidate_root': str(candidates), 'reference_root': str(references), 'config': settings, 'workers': workers, 'jobs': jobs}
    (output / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf8')
    results = []
    # Limit native math threads in newly spawned processes as well as OpenCV.
    os.environ.setdefault('OPENBLAS_NUM_THREADS', '1')
    with ProcessPoolExecutor(max_workers=workers) as pool:
        pending = {pool.submit(_run_job, job, str(cli), settings): job for job in jobs}
        for future in as_completed(pending):
            job = pending[future]
            try:
                entry = future.result()
            except Exception as exc:
                entry = {**job, 'status': 'evaluation_error', 'passed': False, 'score': None, 'error': f'{type(exc).__name__}: {exc}', 'report': None}
            results.append(entry)
            (output / 'progress.json').write_text(json.dumps({'total': len(jobs), 'completed': len(results), 'results': results}, ensure_ascii=False, indent=2), encoding='utf8')
            print(f"[{len(results)}/{len(jobs)}] {job['group']} / {job['sample']}: {entry['status']} {entry['score']}", flush=True)
    results.sort(key=lambda r: (r['group'], r['name']))
    summary = {**manifest, 'results': results, 'total': len(jobs), 'completed': len(results),
               'passed': sum(r['passed'] for r in results), 'failed': sum(r['status'] == 'fail' for r in results),
               'errors': sum(r['status'] not in {'pass', 'fail'} for r in results)}
    (output / 'summary.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding='utf8')
    from .batch_report import publish_batch
    publish_batch(summary, output)
    return summary


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument('--candidates', type=Path, required=True)
    parser.add_argument('--references', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--kicad-cli', type=Path, required=True)
    parser.add_argument('--workers', type=int, default=2)
    args = parser.parse_args()
    evaluate_directory(args.candidates, args.references, args.out, args.kicad_cli, workers=args.workers)
