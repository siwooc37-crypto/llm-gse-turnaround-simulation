"""Resume 18 preserved successes with at most 72 new sends; stop on first new error."""
import argparse
from datetime import datetime,timezone
import hashlib
import json
import socket
import ssl
import time
from pathlib import Path
from openai import OpenAI
import study
import approved_live_run as live
from verify_before_api import DEFAULT,execution_lock

ORIGIN=DEFAULT/'basic_experiment_01'
DEST=DEFAULT/'resume_basic_01'


def lines(path):
    return [json.loads(x) for x in path.read_text(encoding='utf-8').splitlines()]


def hashes(folder):
    return {p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in folder.iterdir() if p.is_file()}


def inspect_origin(origin,config,scenarios):
    frozen=json.loads((origin/'frozen_config.json').read_text(encoding='utf-8'))
    if frozen!=config:
        raise ValueError('Frozen settings mismatch')
    rows=study.read(origin/'basic_results.csv')
    raw=lines(origin/'raw_responses.jsonl'); intents=lines(origin/'request_intents.jsonl')
    expected={(s['scenario_id'],i) for s in scenarios for i in range(1,4)}
    keys=[(r['scenario_id'],int(r['repeat'])) for r in rows]
    assert len(keys)==len(set(keys))==19 and len(raw)==len(intents)==19
    rawmap={r['key']:r for r in raw}; intentmap={r['key']:r for r in intents}
    assert len(rawmap)==len(intentmap)==19
    good=[];bad=[];ids=[]
    for r in rows:
        sid=r['scenario_id']; repeat=int(r['repeat']); k=f'basic:{sid}:{repeat}'
        assert (sid,repeat) in expected and r['source']=='real' and r['variant']=='original'
        s=next(s for s in scenarios if s['scenario_id']==sid)
        prompt,_=study.prompt_for(s,config,'original')
        assert r['prompt']==prompt and json.loads(r['generation_settings'])==config['generation_settings']
        assert intentmap[k]['prompt_hash']==study.digest(prompt)
        assert r['raw_response']==rawmap[k]['raw']
        if r['api_error']=='0' and r['validator_passed']=='1':
            assert rawmap[k]['response_status']=='completed' and rawmap[k]['response_id']
            assert r['raw_response'].strip()==r['applied_choice'] in study.snapshot(s)['waiting']
            outcome=study.outcome(s,r['applied_choice'])['total_delay']
            best=min(study.outcome(s,a)['total_delay'] for a in study.snapshot(s)['waiting'])
            assert float(r['total_delay'])==outcome and float(r['regret'])==outcome-best
            assert int(r['total_tokens'])==int(r['input_tokens'])+int(r['output_tokens'])
            assert r['total_tokens']==str(rawmap[k]['total_tokens'])
            ids.append(rawmap[k]['response_id']);good.append(r)
        else:
            bad.append(r)
    assert len(good)==len(set(ids))==18 and len(bad)==1
    failed=bad[0];assert (failed['scenario_id'],failed['repeat'])==('S07','1')
    done={(r['scenario_id'],int(r['repeat'])) for r in good}
    work=[(s,i) for s in scenarios for i in range(1,4) if (s['scenario_id'],i) not in done]
    assert len(work)==72 and (work[0][0]['scenario_id'],work[0][1])==('S07',1)
    details=dict(scenario_id='S07',repeat=1,error_type=failed['reason'],local_request_key='basic:S07:1',
                 original_ordinal=19,server_request_id=None,response_id=None,
                 server_processing_status='UNKNOWN',billing_status='UNKNOWN',
                 duplicate_billing_risk=True,explanation='No HTTP status, server request ID, response ID or usage was received; cannot retrieve or establish server processing. User explicitly authorized resubmission.')
    return good,work,details


def perform(client,config,s,repeat,client_id):
    prompt,reverse=study.prompt_for(s,config,'original')
    item=dict(key=f'basic:{s["scenario_id"]}:{repeat}',client_request_id=client_id,raw='',error='',
              response_id='',server_request_id='',response_model='',response_status='',
              input_tokens='',output_tokens='',total_tokens='',cached_input_tokens='',usage_json='')
    start=time.perf_counter();details=None
    try:
        r=client.responses.create(model=config['model'],input=prompt,store=False,
                                  extra_headers={'X-Client-Request-Id':client_id},**config['generation_settings'])
        item.update(raw=r.output_text,response_id=r.id,server_request_id=getattr(r,'_request_id',None),
                    response_model=r.model,response_status=r.status)
        if r.usage is not None:
            item.update(input_tokens=r.usage.input_tokens,output_tokens=r.usage.output_tokens,
                        total_tokens=r.usage.total_tokens,cached_input_tokens=getattr(r.usage.input_tokens_details,'cached_tokens',0) or 0,
                        usage_json=r.usage.model_dump_json())
    except Exception as exc:
        item['error']=type(exc).__name__;details=live.safe_exception(exc,client)
    item['seconds']=time.perf_counter()-start
    return item,prompt,reverse,details


def row_from_item(item,prompt,reverse,s,repeat,config):
    v=study.validate_response(s,reverse.get(item['raw'].strip(),item['raw']),item['error'])
    reason=item['error'] or (v['reason'] if not v['validator_passed'] else '')
    if not reason and item['response_status']!='completed':reason='ResponseNotCompleted'
    if not reason and any(item[x]=='' for x in ('input_tokens','output_tokens','total_tokens')):reason='MissingTokenUsage'
    delay=ef=ee=es=regret=''
    if not reason:
        delay=study.outcome(s,v['applied_choice'])['total_delay']
        ds={m:study.outcome(s,study.choose(s,m))['total_delay'] for m in study.METHODS}
        ef,ee,es=[delay-ds[m] for m in study.METHODS]
        regret=delay-min(study.outcome(s,a)['total_delay'] for a in study.snapshot(s)['waiting'])
    row=dict(scenario_id=s['scenario_id'],repeat=repeat,variant='original',source='real',
             model=config['model'],response_model=item['response_model'],prompt=prompt,generation_settings=study.js(config['generation_settings']),
             raw_response=item['raw'],parsed_choice=v['parsed_choice'],generation_violation=v['generation_violation'],
             validator_passed=int(not reason),applied_choice=v['applied_choice'] if not reason else '',fallback_used=0,reason=reason,
             total_delay=delay,extra_fifo=ef,extra_edd=ee,extra_slack=es,regret=regret,
             input_tokens=item['input_tokens'],output_tokens=item['output_tokens'],total_tokens=item['total_tokens'],
             response_seconds=item['seconds'],api_error=int(bool(item['error'])),retry_count=0,cost_usd=study.token_cost(config,item),
             cached_input_tokens=item['cached_input_tokens'],usage_json=item['usage_json'])
    return {k:row[k] for k in study.RESULT_FIELDS}


def resume(client,config,scenarios,origin,dest):
    good,work,failed=inspect_origin(origin,config,scenarios)
    original_hashes=hashes(origin)
    dest.mkdir(exist_ok=False) # Previous attempt (even ambiguous) must never silently be reissued.
    (dest/'preflight.json').write_text(json.dumps(dict(original_hashes=original_hashes,original_successes=18,
        planned_new_sends=72,failed_request=failed,config_hash=study.digest(config)),indent=2),encoding='utf-8')
    (dest/'frozen_config.json').write_text(json.dumps(config,indent=2),encoding='utf-8')
    summary=dict(status='RUNNING',started_utc=datetime.now(timezone.utc).isoformat(),
                 new_sends=0,new_successes=0,max_new_sends=72,automatic_retries=0,sensitivity_calls=0,
                 failed_prior_request=failed)
    new=[]
    try:
        for s,repeat in work:
            if summary['new_sends']>=72:raise RuntimeError('New-send budget exhausted')
            ordinal=summary['new_sends']+1
            client_id=f'gse-resume01-{s["scenario_id"]}-{repeat}-{ordinal}'
            prompt,_=study.prompt_for(s,config,'original')
            live.journal(dest/'request_intents.jsonl',dict(key=f'basic:{s["scenario_id"]}:{repeat}',
                ordinal=ordinal,client_request_id=client_id,prompt_hash=study.digest(prompt),
                resubmission_of_unknown_attempt=(ordinal==1)))
            summary['new_sends']+=1
            item,prompt,reverse,details=perform(client,config,s,repeat,client_id)
            live.journal(dest/'raw_responses.jsonl',item) # Durable original before validation.
            if details:live.journal(dest/'error_diagnostics.jsonl',dict(key=item['key'],**details))
            row=row_from_item(item,prompt,reverse,s,repeat,config)
            study.append(dest/'new_results.csv',row)
            assert study.read(dest/'new_results.csv')[-1]['raw_response']==item['raw']
            print(f'resume {ordinal}/72 {s["scenario_id"]} repeat={repeat} choice={row["applied_choice"]} '
                  f'tokens={item["total_tokens"]} seconds={item["seconds"]:.3f} status={row["reason"] or "OK"}',flush=True)
            if row['reason']:
                summary.update(status='HALTED',halt_reason=row['reason'],last_request=item['key'])
                break
            summary['new_successes']+=1;new.append(row)
        if summary['status']!='HALTED':
            merged=good+new
            assert len(merged)==90 and len({(r['scenario_id'],int(r['repeat'])) for r in merged})==90
            assert all(sum(r['scenario_id']==s['scenario_id'] for r in merged)==3 for s in scenarios)
            assert len({x['response_id'] for x in lines(origin/'raw_responses.jsonl') if x['response_id']}|
                       {x['response_id'] for x in lines(dest/'raw_responses.jsonl')})==90
            study.write(dest/'valid_results.csv',merged,study.RESULT_FIELDS)
            loaded=study.read(dest/'valid_results.csv')
            assert loaded[:18]==good # Identical values; original files remain byte-for-byte unchanged.
            summary.update(status='COMPLETED',valid_results=90,original_successes_preserved=18)
    except BaseException as exc:
        summary.update(status='INTERRUPTED',halt_reason=type(exc).__name__)
        live.journal(dest/'error_diagnostics.jsonl',live.safe_exception(exc,client))
        raise
    finally:
        summary['original_files_unchanged']=hashes(origin)==original_hashes
        summary['finished_utc']=datetime.now(timezone.utc).isoformat()
        (dest/'execution_summary.json').write_text(json.dumps(summary,indent=2),encoding='utf-8')
        print(json.dumps(summary,indent=2),flush=True)
    return summary


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--allow-paid-api',action='store_true')
    a=p.parse_args()
    with execution_lock(DEFAULT):
        config,scenarios=study.load(DEFAULT)
        good,work,failed=inspect_origin(ORIGIN,config,scenarios)
        if not a.allow_paid_api:
            print(json.dumps(dict(successes=len(good),missing=len(work),failed=failed),indent=2));return
        if DEST.exists():raise RuntimeError('Resume attempt already exists; no calls will be reissued')
        # No paid probe. Fresh TLS connection checks connectivity only, not API authentication or billing.
        with socket.create_connection(('api.openai.com',443),timeout=10) as connection:
            with ssl.create_default_context().wrap_socket(connection,server_hostname='api.openai.com'):
                print('DNS/TCP/TLS connectivity PASS; transient nature of previous error remains unproven',flush=True)
        key=live.load_key()
        with OpenAI(api_key=key,base_url='https://api.openai.com/v1',max_retries=0,timeout=30.0,
                    default_headers={'Accept-Encoding':'identity'}) as client:
            resume(client,config,scenarios,ORIGIN,DEST)

if __name__=='__main__':
    try:main()
    except Exception as exc:
        try:redactor=type('Redactor',(),{'api_key':live.load_key()})()
        except Exception:redactor=None
        print(json.dumps(live.safe_exception(exc,redactor),indent=2));raise SystemExit(1)
