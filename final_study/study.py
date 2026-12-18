"""Frozen, synthetic four-aircraft study. No network except explicit run --allow-paid-api."""
import argparse
import csv
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import platform
import random
import statistics as st
import time
from simulation import simulate

ROOT = Path(__file__).parent
METHODS = ('FIFO', 'EDD', 'SLACK')
SEED = 20261116
TEMPLATE = '''Synthetic airport experiment, all times in minutes.
Choose the next aircraft for GSE1 to minimize sum(max(0, service_finish - scheduled_departure)).
Only waiting aircraft are allowed. Completed/working aircraft cannot be assigned.
Tasks are nonpreemptive; each GSE serves one aircraft, each aircraft receives one service.
After this decision all subsequent assignments use FIFO (arrival, then original ID).
GSE2 restriction blocks NEW assignments only, interval [start,end); existing work continues.
All listed schedules and restrictions are known now. No other disruption occurs.
Public operating state (list order is fixed):
{state}
Reply with exactly one allowed aircraft ID and no other text.'''


def js(x):
    return json.dumps(x, ensure_ascii=False, sort_keys=True)


def digest(x):
    return hashlib.sha256(js(x).encode()).hexdigest()


def read(path):
    if not path.exists():
        return []
    with path.open(encoding='utf-8-sig', newline='') as f:
        return list(csv.DictReader(f))


def write(path, rows, fields=None):
    rows = list(rows)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('x', encoding='utf-8-sig', newline='') as f:
        w = csv.DictWriter(f, fieldnames=fields or list(rows[0]))
        w.writeheader()
        w.writerows(rows)


def append(path, row):
    new = not path.exists()
    with path.open('a', encoding='utf-8-sig', newline='') as f:
        w = csv.DictWriter(f, fieldnames=list(row))
        if new:
            w.writeheader()
        w.writerow(row)
        f.flush()
        os.fsync(f.fileno())


def kwargs(s):
    return dict(aircraft=s['aircraft'], disruption='GSE_RESTRICTION',
                restriction=tuple(s['restriction']), gse_available=tuple(s['gse_available']),
                decision_time=s['decision_time'])


def snapshot(s):
    return simulate(**kwargs(s), before_decision=True)


def choose(s, method):
    snap = snapshot(s)
    waiting = [a for a in s['aircraft'] if a['name'] in snap['waiting']]
    keys = {'FIFO': lambda a: (a['arrival'], a['name']),
            'EDD': lambda a: (a['departure'], a['name']),
            'SLACK': lambda a: (a['departure'] - snap['time'] - a['service'], a['name'])}
    return min(waiting, key=keys[method])['name']


def outcome(s, choice):
    result = simulate(**kwargs(s), external_choice=choice)
    assert result['decision_log'][0]['applied']
    return result


def invariants(s, result):
    records = result['results']
    assert len(records) == 4 and len({r['name'] for r in records}) == 4
    for r in records:
        a = next(a for a in s['aircraft'] if a['name'] == r['name'])
        assert r['finish'] == r['start'] + a['service']
        assert r['start'] >= a['arrival']
        assert r['delay'] == max(0, r['finish'] - a['departure'])
        assert r['start'] >= s['gse_available'][int(r['gse'][-1]) - 1]
        if r['gse'] == 'GSE2':
            assert not s['restriction'][0] <= r['start'] < s['restriction'][1]
    for gse in ('GSE1', 'GSE2'):
        jobs = sorted((r for r in records if r['gse'] == gse), key=lambda r: r['start'])
        assert all(a['finish'] <= b['start'] for a, b in zip(jobs, jobs[1:]))
    assert result['total_delay'] == sum(r['delay'] for r in records)


def reference():
    return dict(aircraft=[dict(name=n, arrival=a, departure=d, service=p)
                         for n, a, d, p in [('A', 0, 60, 20), ('B', 5, 90, 20),
                                             ('C', 10, 30, 10), ('D', 15, 70, 25)]],
                restriction=[10, 40], gse_available=[0, 0], decision_time=20)


def verify_model():
    s = reference()
    r = outcome(s, 'D')
    c = next(x for x in r['results'] if x['name'] == 'C')
    assert (c['start'], c['finish'], r['total_delay']) == (40, 50, 20)
    assert s['aircraft'][2]['departure'] == 30
    invariants(s, r)
    assert r == outcome(s, 'D')
    snap = snapshot(s)
    assert snap['waiting'] == ['C', 'D']
    assert snap['aircraft']['A'] == 'completed' and snap['aircraft']['B'] == 'working'
    events = [e['event'] for e in r['event_log'] if e['time'] == 20]
    assert events.index('gse_release') < events.index('external_decision') < events.index('assignment')
    # End is inclusive for availability; start is exclusive for new assignments.
    at40 = [e for e in r['event_log'] if e['time'] == 40]
    assert next(e['sequence'] for e in at40 if e['event'] == 'restriction_end') < next(e['sequence'] for e in at40 if e['event'] == 'assignment')
    return r


def classify(s):
    choices = {m: choose(s, m) for m in METHODS}
    losses = {a: outcome(s, a)['total_delay'] for a in snapshot(s)['waiting']}
    tags = []
    if len(set(choices.values())) == 1:
        tags.append('all_agree')
    if choices['FIFO'] != choices['EDD']:
        tags.append('fifo_edd_differ')
    if choices['SLACK'] != choices['EDD']:
        tags.append('slack_edd_differ')
    equal = json.loads(js(s))
    for a in equal['aircraft']:
        if a['name'] in losses:
            a['service'] = 15
    equal_losses = {a: outcome(equal, a)['total_delay'] for a in losses}
    delta = lambda x: x[list(losses)[0]] - x[list(losses)[1]]
    if (delta(losses) > 0) != (delta(equal_losses) > 0) or (delta(losses) < 0) != (delta(equal_losses) < 0):
        tags.append('service_changes_preference')
    availability = json.loads(js(s))
    availability['restriction'][1] += 15
    later_losses = {a: outcome(availability, a)['total_delay'] for a in losses}
    if delta(losses) != delta(later_losses):
        tags.append('availability_changes_loss')
    return choices, losses, tags


def validate_response(s, raw, error=''):
    parsed = raw.strip() if isinstance(raw, str) else ''
    allowed = snapshot(s)['waiting']
    valid = not error and parsed in allowed
    reason = error or ('' if valid else 'not_waiting' if parsed in 'ABCD' and len(parsed) == 1 else 'invalid_format_or_id')
    return dict(parsed_choice=parsed if len(parsed) == 1 else '',
                generation_violation=int(not valid) if not error else '',
                validator_passed=int(valid), applied_choice=parsed if valid else choose(s, 'FIFO'),
                fallback_used=int(not valid), reason=reason)


def validation_tests():
    s = reference()
    cases = [('completed', 'A', ''), ('working', 'B', ''), ('unknown', 'Z', ''),
             ('empty', '', ''), ('multiple', 'C D', ''), ('format', 'Choose C', ''),
             ('api_error', '', 'APIError'), ('timeout', '', 'APITimeoutError'), ('valid', 'D', '')]
    rows = []
    for name, raw, error in cases:
        v = validate_response(s, raw, error)
        expected = name == 'valid'
        passed = bool(v['validator_passed']) == expected and v['applied_choice'] == ('D' if expected else 'C')
        assert passed
        rows.append(dict(test_id=name, input=raw or error, source='injected_mock',
                         expected='accept' if expected else 'reject_fifo', actual=v['validator_passed'],
                         fallback_used=v['fallback_used'], reason=v['reason'], passed=passed))
    return rows


def prepare(folder, model):
    if folder.exists():
        raise ValueError('Use a new output folder; frozen results are never overwritten')
    ref = verify_model()
    rng = random.Random(SEED)
    candidates = []
    seen = set()
    for i in range(800):
        t = rng.choice([16, 20, 24, 28])
        names = list('ABCD')
        rng.shuffle(names)
        ac = [dict(name=names[0], arrival=0, departure=t+40, service=t),
              dict(name=names[1], arrival=3, departure=t+65, service=t+3),
              dict(name=names[2], arrival=rng.randint(6, 9), departure=t+rng.randint(0, 45), service=rng.randint(5, 35)),
              dict(name=names[3], arrival=rng.randint(10, 14), departure=t+rng.randint(0, 45), service=rng.randint(5, 35))]
        s = dict(aircraft=sorted(ac, key=lambda a: a['name']), decision_time=t,
                 restriction=[8, t+rng.choice([10, 15, 20, 30])], gse_available=[0, rng.choice([0, 1, 2])])
        snap = snapshot(s)
        assert len(snap['waiting']) == 2 and snap['gse']['GSE1']['available']
        assert not snap['gse']['GSE2']['available']
        h = digest(s)
        if h in seen:
            continue
        seen.add(h)
        choices, losses, tags = classify(s)
        candidates.append((s, choices, losses, tags))
    required = ['all_agree', 'fifo_edd_differ', 'slack_edd_differ', 'service_changes_preference', 'availability_changes_loss']
    selected = []
    for tag in required:
        selected.append(next(c for c in candidates if tag in c[3] and c not in selected))
    selected += [c for c in candidates if c not in selected][:30-len(selected)]
    assert len(selected) == 30
    scenario_rows, baselines, events, scenarios = [], [], [], []
    for i, (s, choices, losses, tags) in enumerate(selected, 1):
        sid = f'S{i:02}'
        s = dict(s, scenario_id=sid, tags=tags)
        scenarios.append(s)
        scenario_rows.append(dict(scenario_id=sid, scenario_json=js(s), tags=';'.join(tags)))
        best = min(losses.values())
        best_choices = ';'.join(a for a, d in losses.items() if d == best)
        for m, a in list(choices.items()) + [('BEST', next(a for a, d in losses.items() if d == best))]:
            baselines.append(dict(scenario_id=sid, method=m, choice=a, total_delay=losses[a],
                                  best_choices=best_choices, regret=losses[a]-best))
        for a in losses:
            r = outcome(s, a)
            invariants(s, r)
            assert r == outcome(s, a)
            events += [dict(scenario_id=sid, choice=a, **e) for e in r['event_log']]
    folder.mkdir(parents=True)
    write(folder/'scenarios.csv', scenario_rows)
    write(folder/'baseline_results.csv', baselines)
    write(folder/'event_log.csv', [dict(scenario_id='C_FIRST_REPRO', choice='D', **e) for e in ref['event_log']] + events)
    write(folder/'validation_tests.csv', validation_tests())
    representative = []
    for tag in required:
        sid = next(s['scenario_id'] for s in scenarios if tag in s['tags'])
        if sid not in representative:
            representative.append(sid)
    config = dict(model=model, generation_settings={'max_output_tokens':128, 'reasoning':{'effort':'none'}, 'service_tier':'default'}, prompt_template=TEMPLATE,
                  seed=SEED, repeats=3, data_source='researcher-defined synthetic data',
                  scenario_hash=digest(scenarios), source_hash=source_hash(),
                  python=platform.python_version(), simpy=importlib.metadata.version('simpy'),
                  openai=importlib.metadata.version('openai'), platform=platform.platform(),
                  selection='800 seeded candidates; first coverage witness for 5 measured tags, then candidate order',
                  sensitivity=dict(scenarios=representative, variants=['original','reverse','swap'], repeats=3,
                                   selection='first final scenario per coverage tag; deduplicated'),
                  pricing=dict(input_per_million=.10, cached_input_per_million=.01, output_per_million=.50,
                               cache_write_per_million=.125, verified_date='2026-11-16',
                               source='https://developers.openai.com/api/docs/models/gpt-6-luna') if model=='gpt-6-luna' else None,
                  pricing_reason='Pre-run input/output usage is unknown; no paid token counting call. Standard rates verified for gpt-6-luna only.',
                  retry_policy='No retries; SDK max_retries=0; API failures recorded with FIFO fallback',
                  analysis_unit='scenario; average repetitions first',
                  commands=['python final_study/study.py prepare', 'python final_study/study.py mock',
                            'python final_study/study.py run --allow-paid-api', 'python final_study/study.py analyze'])
    (folder/'experiment_config.json').write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding='utf-8')
    write(folder/'llm_results.csv', [], RESULT_FIELDS)
    write(folder/'analysis_summary.csv', [dict(scope='real_llm', metric='status', value='NOT_RUN')])
    print(f'Prepared {len(scenarios)} scenarios, {len(baselines)} baselines, validator 9/9; API calls=0')


def source_hash():
    return digest({p: (ROOT/p).read_text(encoding='utf-8-sig') for p in ('simulation.py','study.py')})


def prompt_for(s, config, variant):
    snap = snapshot(s)
    mapping = {a: a for a in 'ABCD'}
    if variant == 'swap':
        mapping = dict(zip('ABCD', 'DCBA'))
    ac = [dict(a, name=mapping[a['name']], status=snap['aircraft'][a['name']]) for a in s['aircraft']]
    allowed = [mapping[a] for a in snap['waiting']]
    if variant == 'reverse':
        ac.reverse()
        allowed.reverse()
    state = dict(time=snap['time'], aircraft=ac, allowed=allowed,
                 gse=snap['gse'], restriction=s['restriction'],
                 fifo_tie_order=[mapping[a] for a in 'ABCD'])
    return config['prompt_template'].format(state=js(state)), {v:k for k,v in mapping.items()}


RESULT_FIELDS = ['scenario_id','repeat','variant','source','model','response_model','prompt','generation_settings',
                 'raw_response','parsed_choice','generation_violation','validator_passed','applied_choice',
                 'fallback_used','reason','total_delay','extra_fifo','extra_edd','extra_slack','regret',
                 'input_tokens','output_tokens','total_tokens','response_seconds','api_error','retry_count','cost_usd','cached_input_tokens','usage_json']


def token_cost(config, item):
    pricing = config.get('pricing')
    if not pricing or item['input_tokens']=='' or item['output_tokens']=='':
        return ''
    cached = item.get('cached_input_tokens',0) or 0
    # Token-based Standard-tier estimate. Additional cache-write/account charges
    # may not be exposed by usage; the full usage JSON is retained for reconciliation.
    return ((item['input_tokens']-cached)*pricing['input_per_million'] +
            cached*pricing['cached_input_per_million'] +
            item['output_tokens']*pricing['output_per_million'])/1_000_000


def load(folder):
    config = json.loads((folder/'experiment_config.json').read_text(encoding='utf-8'))
    scenarios = [json.loads(r['scenario_json']) for r in read(folder/'scenarios.csv')]
    assert digest(scenarios) == config['scenario_hash'], 'Scenario set changed'
    assert source_hash() == config['source_hash'], 'Code changed; create a new study'
    return config, scenarios


def run(folder, mock=False, paid=False, sensitivity=False):
    config, scenarios = load(folder)
    if not mock and not paid:
        raise ValueError('Paid calls require run --allow-paid-api (and separate sensitivity approval)')
    if sensitivity:
        scenarios = [s for s in scenarios if s['scenario_id'] in config['sensitivity']['scenarios']]
    variants = config['sensitivity']['variants'] if sensitivity else ['original']
    out = folder/('mock_sensitivity' if sensitivity else 'mock') if mock else folder/('sensitivity' if sensitivity else '.')
    out.mkdir(parents=True, exist_ok=True)
    path = out/'llm_results.csv'
    manifest = dict(config=config, sensitivity=sensitivity, source='mock' if mock else 'real')
    manifest_path = out/('mock_manifest.json' if mock else 'run_manifest.json')
    if manifest_path.exists():
        assert json.loads(manifest_path.read_text(encoding='utf-8')) == manifest, 'Frozen run settings changed'
    else:
        manifest_path.write_text(js(manifest), encoding='utf-8')
    rows = read(path)
    done = {(r['scenario_id'], int(r['repeat']), r['variant']) for r in rows}
    assert len(done) == len(rows), 'Duplicate completed rows'
    total = len(scenarios)*3*len(variants)
    print(f'Planned={total}, completed={len(done)}, remaining={total-len(done)}, model={config["model"]}')
    print('Cost estimate unavailable: '+config['pricing_reason'])
    if not mock:
        from openai import OpenAI
        client = OpenAI(max_retries=0, timeout=30)
    rawpath = out/'raw_responses.jsonl'
    cached = {}
    if rawpath.exists():
        for line in rawpath.read_text(encoding='utf-8').splitlines():
            item = json.loads(line)
            cached[item['key']] = item
    # A durable intent prevents accidental duplicate billing across crash/response-save gaps.
    intent_path = out/'pending_call.json'
    for s in scenarios:
        for variant in variants:
            prompt, reverse = prompt_for(s, config, variant)
            for repeat in range(1,4):
                key_tuple = (s['scenario_id'], repeat, variant)
                key = js(key_tuple)
                if key_tuple in done:
                    continue
                if key in cached:
                    item = cached[key]
                else:
                    if intent_path.exists():
                        raise RuntimeError('Unresolved in-flight call; inspect pending_call.json before any manual recovery. No automatic reissue.')
                    intent_path.write_text(js(dict(key=key, source='mock' if mock else 'real')), encoding='utf-8')
                    raw, err, it, ot, tt, response_model = '', '', '', '', '', ''
                    cached_tokens, usage_json = '', ''
                    start = time.perf_counter()
                    if mock:
                        raw = {'original':lambda: next(v for v,k in reverse.items() if k == choose(s,'FIFO')),
                               'reverse':lambda: next(v for v,k in reverse.items() if k == choose(s,'EDD')),
                               'swap':lambda: next(v for v,k in reverse.items() if k == choose(s,'SLACK'))}[variant]()
                        if repeat == 2:
                            raw = 'INVALID'
                        if repeat == 3:
                            err, raw = 'APITimeoutError', ''
                    else:
                        try:
                            r = client.responses.create(model=config['model'], input=prompt, store=False, **config['generation_settings'])
                            raw, response_model = r.output_text, r.model
                            if r.usage:
                                it, ot, tt = r.usage.input_tokens, r.usage.output_tokens, r.usage.total_tokens
                                cached_tokens = getattr(r.usage.input_tokens_details,'cached_tokens',0) or 0
                                usage_json = r.usage.model_dump_json()
                        except Exception as exc:
                            # Exception text can contain request data; persist type only.
                            err = type(exc).__name__
                    item = dict(key=key, raw=raw, error=err, input_tokens=it, output_tokens=ot, total_tokens=tt,
                                response_model=response_model, cached_input_tokens=cached_tokens, usage_json=usage_json, seconds=time.perf_counter()-start)
                    with rawpath.open('a', encoding='utf-8') as f:
                        f.write(js(item)+'\n')
                        f.flush()
                        os.fsync(f.fileno())
                restored = reverse.get(item['raw'].strip(), item['raw'])
                v = validate_response(s, restored, item['error'])
                delay = outcome(s, v['applied_choice'])['total_delay']
                baselines = {m:outcome(s,choose(s,m))['total_delay'] for m in METHODS}
                best = min(outcome(s,a)['total_delay'] for a in snapshot(s)['waiting'])
                row = dict(scenario_id=s['scenario_id'], repeat=repeat, variant=variant, source='mock' if mock else 'real',
                           model=config['model'], response_model=item['response_model'], prompt=prompt,
                           generation_settings=js(config['generation_settings']), raw_response=item['raw'], **v,
                           total_delay=delay, extra_fifo=delay-baselines['FIFO'], extra_edd=delay-baselines['EDD'],
                           extra_slack=delay-baselines['SLACK'], regret=delay-best, input_tokens=item['input_tokens'],
                           output_tokens=item['output_tokens'], total_tokens=item['total_tokens'], response_seconds=item['seconds'],
                           api_error=int(bool(item['error'])), retry_count=0,
                           cost_usd=token_cost(config,item) if not mock else '',
                           cached_input_tokens=item.get('cached_input_tokens',''), usage_json=item.get('usage_json',''))
                row = {k:row[k] for k in RESULT_FIELDS}
                append(path,row)
                if intent_path.exists():
                    intent_path.unlink()
                done.add(key_tuple)
    print(f'Completed {len(done)}/{total}; source={"mock" if mock else "real"}')
    return path


def analyze(folder, mock=False, sensitivity=False):
    sub = ('mock_sensitivity' if sensitivity else 'mock') if mock else ('sensitivity' if sensitivity else '')
    target = folder/sub
    rows = read(target/'llm_results.csv')
    if not rows:
        print('No real LLM results; performance/cost analysis unavailable')
        return
    groups = {}
    for r in rows:
        groups.setdefault((r['scenario_id'],r['variant']), []).append(r)
    summary = []
    means = {m:[] for m in ('total_delay','regret','extra_fifo','extra_edd','extra_slack')}
    per = []
    for (sid,variant), group in groups.items():
        entry = dict(scenario_id=sid, variant=variant, completed=len(group),
                     choice_varies=len({r['applied_choice'] for r in group})>1,
                     best_choice_rate=st.mean(float(r['regret']) == 0 for r in group))
        for m in means:
            value = st.mean(float(r[m]) for r in group)
            entry[m] = value
            means[m].append(value)
        per.append(entry)
    for m,values in means.items():
        for metric,value in [('mean',st.mean(values)),('median',st.median(values)),('max',max(values))]:
            summary.append(dict(scope='mock' if mock else 'real',metric=m+'_'+metric,value=value))
    lat = sorted(float(r['response_seconds']) for r in rows)
    extra = dict(completed_calls=len(rows), scenario_count=len({r['scenario_id'] for r in rows}),
                 response_seconds_mean=st.mean(lat), response_seconds_median=st.median(lat),
                 response_seconds_p95=lat[max(0,__import__('math').ceil(.95*len(lat))-1)],
                 fallback_rate=st.mean(int(r['fallback_used']) for r in rows),
                 validator_rejection_rate=st.mean(1-int(r['validator_passed']) for r in rows),
                 api_error_rate=st.mean(int(r['api_error']) for r in rows),
                 retry_count=sum(int(r['retry_count']) for r in rows),
                 generation_violation_rate=st.mean(int(r['generation_violation']) for r in rows if r['generation_violation']!='') if any(r['generation_violation']!='' for r in rows) else 'NA',
                 total_cost_usd='UNKNOWN: official pricing not verified', average_call_cost_usd='UNKNOWN')
    for field in ('input_tokens','output_tokens','total_tokens'):
        values = [int(r[field]) for r in rows if r[field]!='']
        extra[field+'_sum'] = sum(values) if values else 'NA'
        extra[field+'_mean'] = st.mean(values) if values else 'NA'
    costs = [float(r['cost_usd']) for r in rows if r['cost_usd']!='']
    if costs:
        extra['total_cost_usd'] = sum(costs)
        extra['average_call_cost_usd'] = st.mean(costs)
        extra['cost_coverage_calls'] = len(costs)
        extra['cost_scope'] = 'Standard token estimate; failed requests with unknown usage and extra cache-write/account charges excluded'
    summary += [dict(scope='mock' if mock else 'real',metric=k,value=v) for k,v in extra.items()]
    # Analysis is reproducible; version outputs instead of overwriting prior files.
    stamp = time.time_ns()
    write(target/f'analysis_{stamp}.csv',summary)
    write(target/f'scenario_analysis_{stamp}.csv',per)
    print(f'Analysis: {len(groups)} scenario/variant groups; incomplete repetitions are explicitly counted')


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('command',nargs='?',choices=['prepare','mock','run','analyze'],default=None)
    p.add_argument('--output',type=Path,default=ROOT/'results_final')
    p.add_argument('--model',default='gpt-6-luna')
    p.add_argument('--allow-paid-api',action='store_true')
    p.add_argument('--sensitivity',action='store_true')
    p.add_argument('--approve-sensitivity',action='store_true')
    p.add_argument('--mock',action='store_true')
    a = p.parse_args()
    if a.command == 'prepare':
        prepare(a.output,a.model)
    elif a.command == 'mock':
        run(a.output,mock=True,sensitivity=a.sensitivity)
    elif a.command == 'run':
        if a.sensitivity and not a.approve_sensitivity:
            p.error('Sensitivity requires separate --approve-sensitivity')
        if not a.allow_paid_api:
            p.error('Actual API requires --allow-paid-api')
        run(a.output,paid=True,sensitivity=a.sensitivity)
    elif a.command == 'analyze':
        analyze(a.output,mock=a.mock,sensitivity=a.sensitivity)
    else:
        p.print_help()


if __name__ == '__main__':
    main()
