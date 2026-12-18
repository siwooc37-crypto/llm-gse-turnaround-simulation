"""Prepared 27-call sensitivity study. Default only prepares files; no API call."""
import argparse
import hashlib
import json
from pathlib import Path
import time
import study
from verify_before_api import DEFAULT,execution_lock
import approved_live_run as live
from resume_basic import row_from_item

PLAN=DEFAULT/'sensitivity_prepared_01'


def source_hashes():
    return {n:hashlib.sha256((study.ROOT/n).read_bytes()).hexdigest() for n in
            ('study.py','simulation.py','sensitivity_ready.py','approved_live_run.py','verify_before_api.py','resume_basic.py')}


def make_jobs(config,scenarios):
    ids=config['sensitivity']['scenarios']
    jobs=[]
    for s in scenarios:
        if s['scenario_id'] not in ids:continue
        for variant in config['sensitivity']['variants']:
            prompt,reverse=study.prompt_for(s,config,variant)
            for repeat in range(1,config['sensitivity']['repeats']+1):
                jobs.append(dict(key=f'{s["scenario_id"]}|{variant}|{repeat}',scenario_id=s['scenario_id'],
                    variant=variant,repeat=repeat,prompt=prompt,reverse=reverse,prompt_hash=study.digest(prompt)))
    assert len(jobs)==27 and len({j['key'] for j in jobs})==27
    return jobs


def prepare(folder=PLAN):
    config,scenarios=study.load(DEFAULT)
    jobs=make_jobs(config,scenarios)
    folder.mkdir(exist_ok=False)
    data=dict(config=config,jobs=jobs,source_hashes=source_hashes(),
              real_folder='real',mock_folder='mock',max_lifetime_sends=27,
              retry_policy='No automatic retries; stop on any API/format/usage error. Ambiguous sends require manual review.',
              selected_ids=config['sensitivity']['scenarios'],selection=config['sensitivity']['selection'])
    (folder/'plan.json').write_text(json.dumps(data,indent=2),encoding='utf-8')
    study.write(folder/'prompt_plan.csv',[{k:study.js(v) if isinstance(v,dict) else v for k,v in j.items()} for j in jobs])
    print(f'Prepared {len(jobs)} requests; no API calls')


def load_plan(folder):
    data=json.loads((folder/'plan.json').read_text(encoding='utf-8'))
    config,scenarios=study.load(DEFAULT)
    if data['config']!=config or data['jobs']!=make_jobs(config,scenarios) or data['source_hashes']!=source_hashes():
        raise ValueError('Frozen plan/config/code changed')
    return data,scenarios


def read_journal(path):
    if not path.exists():return []
    return [json.loads(x) for x in path.read_text(encoding='utf-8').splitlines()]


def run_jobs(folder,data,scenarios,send,source='real'):
    target=folder/source
    target.mkdir(exist_ok=True)
    with execution_lock(target):
        jobs=data['jobs'];expected={j['key'] for j in jobs}
        rows=study.read(target/'llm_results.csv')
        keys=[r['job_key'] for r in rows]
        if len(set(keys))!=len(keys) or not set(keys)<=expected or any(r['source']!=source for r in rows):
            raise ValueError('Contaminated or duplicate results')
        if any(r['reason'] for r in rows):raise RuntimeError('Prior error: no automatic retransmission')
        intents=read_journal(target/'request_intents.jsonl')
        raw=read_journal(target/'raw_responses.jsonl')
        ik=[x['key'] for x in intents];rk=[x['key'] for x in raw]
        if len(set(ik))!=len(ik) or len(set(rk))!=len(rk) or not set(rk)<=set(ik)<=expected:
            raise ValueError('Invalid journal')
        if set(ik)-set(rk):raise RuntimeError('Unresolved in-flight request; no automatic reissue')
        if set(keys)-set(rk):raise ValueError('CSV row without raw response')
        cache={x['key']:x for x in raw};done=set(keys)
        summary=dict(status='RUNNING',source=source,completed_before=len(done),new_sends=0,
                     lifetime_sends=len(intents),max_lifetime_sends=27,automatic_retries=0)
        try:
            for j in jobs:
                if j['key'] in done:continue
                if j['key'] in cache:
                    item=cache[j['key']]
                else:
                    if summary['lifetime_sends']>=27:raise RuntimeError('27-request budget exhausted')
                    live.journal(target/'request_intents.jsonl',dict(key=j['key'],prompt_hash=j['prompt_hash']))
                    summary['lifetime_sends']+=1;summary['new_sends']+=1
                    t=time.perf_counter()
                    try:
                        item=send(j)
                    except Exception as exc:
                        item=dict(raw='',error=type(exc).__name__,response_id='',response_status='',response_model='',
                                  input_tokens='',output_tokens='',total_tokens='',cached_input_tokens='',usage_json='')
                        live.journal(target/'error_diagnostics.jsonl',dict(key=j['key'],**live.safe_exception(exc)))
                    item.update(key=j['key'],seconds=time.perf_counter()-t)
                    live.journal(target/'raw_responses.jsonl',item)
                s=next(s for s in scenarios if s['scenario_id']==j['scenario_id'])
                row=row_from_item(item,j['prompt'],j['reverse'],s,j['repeat'],data['config'])
                row.update(variant=j['variant'],source=source,job_key=j['key'],display_choice=item['raw'].strip())
                if source=='mock':row['cost_usd']=''
                study.append(target/'llm_results.csv',row)
                assert study.read(target/'llm_results.csv')[-1]['raw_response']==item['raw']
                done.add(j['key'])
                print(f'{source} {len(done)}/27 {j["key"]}: {row["reason"] or "OK"}',flush=True)
                if row['reason']:
                    summary.update(status='HALTED',halt_reason=row['reason']);break
            if summary['status']!='HALTED':
                if done!=expected:raise RuntimeError('Incomplete result set')
                summary['status']='COMPLETED'
        finally:
            summary['completed_rows']=len(done)
            (target/'execution_summary.json').write_text(json.dumps(summary,indent=2),encoding='utf-8')
        return summary


def sender(client,config):
    def send(j):
        r=client.responses.create(model=config['model'],input=j['prompt'],store=False,
                                  extra_headers={'X-Client-Request-Id':'gse-sensitivity-'+j['key'].replace('|','-')},
                                  **config['generation_settings'])
        usage=r.usage
        return dict(raw=r.output_text,error='',response_id=r.id,response_status=r.status,response_model=r.model,
                    server_request_id=getattr(r,'_request_id',None),input_tokens=usage.input_tokens if usage else '',
                    output_tokens=usage.output_tokens if usage else '',total_tokens=usage.total_tokens if usage else '',
                    cached_input_tokens=(getattr(usage.input_tokens_details,'cached_tokens',0) or 0) if usage else '',
                    usage_json=usage.model_dump_json() if usage else '')
    return send


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('command',choices=['prepare','run'],nargs='?',default='prepare')
    p.add_argument('--allow-paid-api',action='store_true')
    p.add_argument('--approve-sensitivity',action='store_true')
    a=p.parse_args()
    if a.command=='prepare':prepare();return
    if not a.allow_paid_api or not a.approve_sensitivity:
        p.error('Requires --allow-paid-api AND separate --approve-sensitivity')
    with execution_lock(DEFAULT):
        data,scenarios=load_plan(PLAN)
        from openai import OpenAI
        with OpenAI(api_key=live.load_key(),base_url='https://api.openai.com/v1',max_retries=0,timeout=30,
                    default_headers={'Accept-Encoding':'identity'}) as client:
            run_jobs(PLAN,data,scenarios,sender(client,data['config']))

if __name__=='__main__':main()
