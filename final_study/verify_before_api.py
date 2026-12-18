"""Offline final audit and guarded execution. Default performs no API calls."""
import argparse
from contextlib import contextmanager
import json
import math
import os
from pathlib import Path
import statistics
import study

ROOT=Path(__file__).parent
DEFAULT=ROOT/'results_final'

@contextmanager
def execution_lock(folder):
    path=folder/'verified_execution.lock'
    try:
        handle=path.open('x',encoding='utf-8')
    except FileExistsError:
        raise RuntimeError('Another execution or unresolved stale lock exists; do not reissue calls')
    try:
        with handle:
            handle.write(study.js(dict(pid=os.getpid())))
            handle.flush()
            os.fsync(handle.fileno())
        yield
    finally:
        path.unlink()


def check_records(folder, scenarios, sensitivity=False):
    target=folder/'sensitivity' if sensitivity else folder
    variants=['original','reverse','swap'] if sensitivity else ['original']
    expected={(s['scenario_id'],i,v) for s in scenarios for i in range(1,4) for v in variants}
    rows=study.read(target/'llm_results.csv')
    keys=[]
    for r in rows:
        if r['source']!='real':
            raise ValueError('Mock/unknown source in real results')
        key=(r['scenario_id'],int(r['repeat']),r['variant'])
        if key not in expected:
            raise ValueError('Unexpected experiment key')
        keys.append(key)
    if len(set(keys))!=len(keys):
        raise ValueError('Duplicate result keys')
    raw=target/'raw_responses.jsonl'
    rawkeys=[]
    if raw.exists():
        for line in raw.read_text(encoding='utf-8').splitlines():
            key=tuple(json.loads(json.loads(line)['key']))
            if key not in expected:
                raise ValueError('Unexpected journal key')
            rawkeys.append(key)
        if len(set(rawkeys))!=len(rawkeys):
            raise ValueError('Duplicate journal keys')
    return dict(planned=len(expected),completed=len(rows),remaining=len(expected)-len(rows),journal=len(rawkeys))


def audit(folder):
    config,scenarios=study.load(folder)
    baselines={}
    for r in study.read(folder/'baseline_results.csv'):
        baselines[(r['scenario_id'],r['method'])]=r
    counts=dict(all_agree=0,not_all_agree=0,all_different=0,
                fifo_edd_agree=0,fifo_edd_differ=0,edd_slack_agree=0,edd_slack_differ=0,
                fifo_slack_agree=0,fifo_slack_differ=0)
    records=[]
    for s in scenarios:
        sid=s['scenario_id']
        choices={m:study.choose(s,m) for m in study.METHODS}
        losses={a:study.outcome(s,a)['total_delay'] for a in study.snapshot(s)['waiting']}
        best=min(losses.values())
        row=dict(scenario_id=sid,**{m.lower()+'_choice':a for m,a in choices.items()},
                 best_choices=';'.join(a for a,d in losses.items() if d==best),
                 slack_delay=losses[choices['SLACK']],best_delay=best,
                 slack_matches_best=losses[choices['SLACK']]==best,
                 both_choices_tied=len(set(losses.values()))==1)
        for m in study.METHODS:
            stored=baselines[(sid,m)]
            assert stored['choice']==choices[m] and float(stored['total_delay'])==losses[choices[m]]
        assert float(baselines[(sid,'BEST')]['total_delay'])==best
        records.append(row)
        counts['all_agree' if len(set(choices.values()))==1 else 'not_all_agree']+=1
        counts['all_different']+=int(len(set(choices.values()))==3)
        for a,b,label in [('FIFO','EDD','fifo_edd'),('EDD','SLACK','edd_slack'),('FIFO','SLACK','fifo_slack')]:
            counts[label+('_agree' if choices[a]==choices[b] else '_differ')]+=1
    selected=[s for s in scenarios if s['scenario_id'] in config['sensitivity']['scenarios']]
    costs=[]
    for name,subset,variants in [('basic',scenarios,['original']),('sensitivity',selected,['original','reverse','swap'])]:
        prompts=[study.prompt_for(s,config,v)[0] for s in subset for v in variants for _ in range(3)]
        # Explicit heuristic, not a model-specific token count. JSON punctuation is token-heavy.
        chars=sum(len(p) for p in prompts)
        estimated_input=sum(math.ceil(len(p)/3)+32 for p in prompts)
        low=sum(math.ceil(len(p)/4)+32 for p in prompts)
        high=sum(math.ceil(len(p)/2)+32 for p in prompts)
        output=len(prompts)*3 # one ID plus possible formatting/end overhead
        cap=len(prompts)*config['generation_settings']['max_output_tokens']
        rates=config['pricing']
        cost=lambda it,ot:(it*rates['input_per_million']+ot*rates['output_per_million'])/1e6
        costs.append(dict(experiment=name,calls=len(prompts),prompt_characters=chars,
                          estimated_input=estimated_input,input_heuristic_low=low,input_heuristic_high=high,
                          expected_output_assumption=output,output_cap=cap,
                          estimated_cost_usd=cost(estimated_input,output),
                          heuristic_high_input_output_cap_cost_usd=cost(high,cap),
                          assumptions='ASCII/English JSON: chars/3 +32 overhead per request (range chars/4..chars/2); output 3/request; uncached Standard; no additional charges. Heuristic range is NOT a hard bound.'))
    basic=check_records(folder,scenarios)
    sens=check_records(folder,selected,True)
    mock_rows=study.read(folder/'mock'/'llm_results.csv')
    mock_sens=study.read(folder/'mock_sensitivity'/'llm_results.csv')
    assert all(r['source']=='mock' for r in mock_rows+mock_sens)
    return dict(counts=counts,slack_matches_best=sum(r['slack_matches_best'] for r in records),
                tied_scenarios=sum(r['both_choices_tied'] for r in records),
                slack_mean=statistics.mean(r['slack_delay'] for r in records),
                best_mean=statistics.mean(r['best_delay'] for r in records),
                real_basic=basic,real_sensitivity=sens,mock_basic_rows=len(mock_rows),mock_sensitivity_rows=len(mock_sens),
                costs=costs), records


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--output',type=Path,default=DEFAULT)
    p.add_argument('--run',action='store_true')
    p.add_argument('--allow-paid-api',action='store_true')
    p.add_argument('--sensitivity',action='store_true')
    p.add_argument('--approve-sensitivity',action='store_true')
    a=p.parse_args()
    if a.run and not a.allow_paid_api:
        p.error('Explicit --allow-paid-api required')
    if a.run and a.sensitivity and not a.approve_sensitivity:
        p.error('Separate --approve-sensitivity required')
    with execution_lock(a.output):
        report,records=audit(a.output)
        if a.run:
            if not os.environ.get('OPENAI_API_KEY'):
                raise RuntimeError('OPENAI_API_KEY is missing; key value is never printed')
            print(study.js(report['costs']))
            study.run(a.output,paid=True,sensitivity=a.sensitivity)
            study.analyze(a.output,sensitivity=a.sensitivity)
        else:
            import time
            out=ROOT/'verification'/str(time.time_ns())
            out.mkdir(parents=True)
            (out/'audit.json').write_text(json.dumps(report,indent=2),encoding='utf-8')
            study.write(out/'scenario_checks.csv',records)
            study.write(out/'cost_estimates.csv',report['costs'])
            print(json.dumps(report,indent=2))
            print('Saved:',out)

if __name__=='__main__':
    main()
