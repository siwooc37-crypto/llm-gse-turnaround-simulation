"""Final post-hoc sensitivity design. No API calls unless run and both approval flags."""
import argparse
import copy
import hashlib
import json
from pathlib import Path
import study
import sensitivity_ready as engine
import approved_live_run as live
from verify_before_api import DEFAULT,execution_lock

PLAN=DEFAULT/'sensitivity_final_02'
IDS=['S02','S17','S18']
VARIANTS=['original','allowed_reverse','id_swap']
DISPLAY_MAP=dict(zip('ABCD','DCBA'))
RESULTS=DEFAULT/'resume_basic_01'/'valid_results.csv'


def sha(path):return hashlib.sha256(path.read_bytes()).hexdigest()


def source_hashes():
    names=['study.py','simulation.py','sensitivity_ready.py','sensitivity_final.py',
           'approved_live_run.py','verify_before_api.py','resume_basic.py']
    return {n:sha(study.ROOT/n) for n in names}


def run_config(base):
    config=copy.deepcopy(base)
    config['sensitivity']=dict(scenarios=IDS,variants=VARIANTS,repeats=3,
        selection='Post-hoc exploratory analysis of observed failures in the completed 90-call basic study; user-selected S02/S17/S18. Not a representative or independently preselected test set.',
        display_id_mapping=DISPLAY_MAP,order_policy='Only allowed is reversed; aircraft list positions remain unchanged',
        execution_order='scenario ID, then original/allowed_reverse/id_swap, then repetitions 1..3')
    return config


def split_prompt(prompt):
    marker='Public operating state (list order is fixed):\n'
    head,body=prompt.split(marker,1)
    state,suffix=body.split('\nReply',1)
    return head+marker,json.loads(state),'\nReply'+suffix


def relabel(value,mapping):
    if isinstance(value,str):return mapping.get(value,value)
    if isinstance(value,list):return [relabel(x,mapping) for x in value]
    if isinstance(value,dict):return {mapping.get(k,k):relabel(v,mapping) for k,v in value.items()}
    return value


def prompt_for(s,base,variant):
    original,identity=study.prompt_for(s,base,'original')
    if variant=='original':return original,identity
    head,state,tail=split_prompt(original)
    if variant=='allowed_reverse':
        state['allowed']=state['allowed'][::-1]
        reverse=identity
    elif variant=='id_swap':
        state=relabel(state,DISPLAY_MAP)
        reverse={v:k for k,v in DISPLAY_MAP.items()}
    else:raise ValueError('Unknown sensitivity condition')
    return head+study.js(state)+tail,reverse


def make_jobs(base,scenarios):
    jobs=[]
    for sid in IDS:
        s=next(s for s in scenarios if s['scenario_id']==sid)
        for variant in VARIANTS:
            prompt,reverse=prompt_for(s,base,variant)
            for repeat in range(1,4):
                jobs.append(dict(key=f'{sid}|{variant}|{repeat}',scenario_id=sid,variant=variant,
                    repeat=repeat,prompt=prompt,reverse=reverse,prompt_hash=study.digest(prompt)))
    assert len(jobs)==len({j['key'] for j in jobs})==27
    return jobs


def prepare(folder=PLAN):
    base,scenarios=study.load(DEFAULT)
    jobs=make_jobs(base,scenarios)
    data=dict(config=run_config(base),base_config_hash=study.digest(base),jobs=jobs,
        source_hashes=source_hashes(),scenario_hash=base['scenario_hash'],basic_results_hash=sha(RESULTS),
        real_folder='real',mock_folder='mock',max_lifetime_sends=27,selected_ids=IDS,
        selection=run_config(base)['sensitivity']['selection'],
        retry_policy='No automatic retries. Stop on first API, format, or usage error. Unresolved in-flight requests require manual review.',
        basic_results_path=str(RESULTS.relative_to(study.ROOT)),actual_api_calls=0)
    folder.mkdir(exist_ok=False)
    with (folder/'plan.json').open('x',encoding='utf-8') as f:json.dump(data,f,indent=2)
    study.write(folder/'prompt_plan.csv',[{k:study.js(v) if isinstance(v,dict) else v for k,v in j.items()} for j in jobs])
    print('Final sensitivity plan prepared: 3 scenarios x 3 conditions x 3 repeats = 27; API calls=0')


def load_plan(folder=PLAN):
    data=json.loads((folder/'plan.json').read_text(encoding='utf-8'))
    base,scenarios=study.load(DEFAULT)
    if (data['base_config_hash']!=study.digest(base) or data['config']!=run_config(base)
        or data['jobs']!=make_jobs(base,scenarios) or data['source_hashes']!=source_hashes()
        or data['basic_results_hash']!=sha(RESULTS) or data['scenario_hash']!=base['scenario_hash']):
        raise ValueError('Frozen sensitivity inputs, code or basic results changed')
    return data,scenarios


def run_jobs(folder,data,scenarios,send,source='real'):
    # Reuse the previously tested durable journal, per-folder lock, 27-send lifetime
    # limit, raw-first persistence, ID restoration, strict stop, and recovery engine.
    return engine.run_jobs(folder,data,scenarios,send,source=source)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('command',choices=['prepare','run'],nargs='?',default='prepare')
    p.add_argument('--allow-paid-api',action='store_true')
    p.add_argument('--approve-sensitivity',action='store_true')
    a=p.parse_args()
    if a.command=='prepare':prepare();return
    if not (a.allow_paid_api and a.approve_sensitivity):
        p.error('Actual calls require --allow-paid-api AND --approve-sensitivity')
    with execution_lock(DEFAULT):
        data,scenarios=load_plan()
        from openai import OpenAI
        with OpenAI(api_key=live.load_key(),base_url='https://api.openai.com/v1',max_retries=0,timeout=30,
                    default_headers={'Accept-Encoding':'identity'}) as client:
            run_jobs(PLAN,data,scenarios,engine.sender(client,data['config']))

if __name__=='__main__':main()
