"""Approved trial (1) then basic (90), strict stop-on-error. No sensitivity calls."""
import argparse
import ast
import csv
from datetime import datetime, timezone
import json
import os
import re
import traceback
import importlib.metadata
from pathlib import Path
import statistics as st
import sys
import time
from openai import OpenAI
import study
from verify_before_api import DEFAULT, audit, execution_lock

DEST=DEFAULT/'approved_api_experiment'



def safe_exception(exc, client=None):
    """Keep messages and frame locations, never headers, bodies, source lines or locals."""
    secrets=[os.environ.get('OPENAI_API_KEY','')]
    if client is not None:
        value=getattr(client,'api_key',None)
        if isinstance(value,str):
            secrets.append(value)
    def clean(value):
        if not isinstance(value,(str,int,float,type(None))):
            value=type(value).__name__
        text=str(value) if value is not None else None
        if text is None:
            return None
        for secret in secrets:
            if secret:
                text=text.replace(secret,'[REDACTED]')
        text=re.sub(r'(?i)sk-[a-z0-9_-]+','[REDACTED]',text)
        text=re.sub(r'(?i)bearer\s+[^\s,;\"\']+','Bearer [REDACTED]',text)
        text=re.sub(r'(?i)((?:api[_-]?key|authorization)\s*[=:]\s*)[^\s,;]+',
                    r'\1[REDACTED]',text)
        return text[:4000]
    chain=[]
    current=exc
    seen=set()
    while current is not None and id(current) not in seen and len(chain)<6:
        seen.add(id(current))
        chain.append(dict(type=type(current).__name__,message=clean(str(current)),
                          status_code=clean(getattr(current,'status_code',None)),
                          code=clean(getattr(current,'code',None)),
                          request_id=clean(getattr(current,'request_id',None)),
                          frames=[dict(file=clean(f.filename),line=f.lineno,function=clean(f.name))
                                  for f in traceback.extract_tb(current.__traceback__)]))
        current=current.__cause__ or (None if current.__suppress_context__ else current.__context__)
    versions={}
    for package in ('openai','httpx','httpx2','pydantic'):
        try:
            versions[package]=importlib.metadata.version(package)
        except importlib.metadata.PackageNotFoundError:
            pass
    return dict(type=type(exc).__name__,message=clean(str(exc)),chain=chain,
                python=sys.version.split()[0],packages=versions)


def load_key():
    # Parse the literal assignment without executing or printing the user's key file.
    tree=ast.parse((study.ROOT.parent/'run_with_key.py').read_text(encoding='utf-8-sig'))
    for node in ast.walk(tree):
        if isinstance(node,ast.Assign) and isinstance(node.value,ast.Constant) and isinstance(node.value.value,str):
            for target in node.targets:
                if (isinstance(target,ast.Subscript) and isinstance(target.value,ast.Attribute)
                    and isinstance(target.value.value,ast.Name) and target.value.value.id=='os'
                    and target.value.attr=='environ' and isinstance(target.slice,ast.Constant)
                    and target.slice.value=='OPENAI_API_KEY'):
                    key=node.value.value
                    if len(key)>20 and key.isascii():
                        return key
    raise RuntimeError('No usable literal API key assignment; key is never printed')


def journal(path,item):
    with path.open('a',encoding='utf-8') as f:
        f.write(study.js(item)+'\n')
        f.flush()
        os.fsync(f.fileno())


def execute(client,config,scenarios,dest,trial_only=False,basic_only=False):
    if trial_only and basic_only:
        raise ValueError('trial_only and basic_only are mutually exclusive')
    dest.mkdir(exist_ok=False) # An existing attempt must be reviewed, never automatically reissued.
    (dest/'frozen_config.json').write_text(json.dumps(config,indent=2),encoding='utf-8')
    attempts=0
    rows=[]
    start_time=datetime.now(timezone.utc).isoformat()
    summary=dict(status='STARTED',started_utc=start_time,trial_calls=0,basic_calls=0,
                 sensitivity_calls=0,max_total_attempts=1 if trial_only else 90 if basic_only else 91,automatic_retries=0,
                 mode='trial_only' if trial_only else 'basic_only' if basic_only else 'trial_and_basic')
    try:
        phases=[] if basic_only else [('trial',[(scenarios[0],0)])]
        if not trial_only:
            phases.append(('basic',[(s,i) for s in scenarios for i in range(1,4)]))
        for phase,work in phases:
            for s,repeat in work:
                if attempts>=summary['max_total_attempts']:
                    raise RuntimeError('Hard attempt limit reached')
                prompt,reverse=study.prompt_for(s,config,'original')
                request_key=f'{phase}:{s["scenario_id"]}:{repeat}'
                # Persist intent BEFORE submission. Ambiguous outcomes cannot be silently replayed.
                journal(dest/'request_intents.jsonl',dict(key=request_key,model=config['model'],
                       prompt_hash=study.digest(prompt),ordinal=attempts+1))
                attempts+=1
                summary[phase+'_calls']+=1
                begin=time.perf_counter()
                raw=''; error=''; response_model=''; response_id=''; response_status=''
                it=ot=tt=cached=''; usage_json=''
                stage='request'
                response_received=False
                try:
                    response=client.responses.create(model=config['model'],input=prompt,store=False,
                                                     **config['generation_settings'])
                    response_received=True
                    stage='response_text'
                    raw=response.output_text
                    stage='response_metadata'
                    response_model=response.model
                    response_id=response.id
                    response_status=response.status
                    stage='token_usage'
                    if response.usage is not None:
                        it,ot,tt=response.usage.input_tokens,response.usage.output_tokens,response.usage.total_tokens
                        cached=getattr(response.usage.input_tokens_details,'cached_tokens',0) or 0
                        usage_json=response.usage.model_dump_json()
                except Exception as exc:
                    error=type(exc).__name__
                    details=safe_exception(exc,client)
                    details.update(stage=stage,response_received=response_received)
                    summary['error_details']=details
                    journal(dest/'error_diagnostics.jsonl',dict(key=request_key,**details))
                elapsed=time.perf_counter()-begin
                item=dict(key=request_key,raw=raw,error=error,response_model=response_model,
                          response_id=response_id,response_status=response_status,input_tokens=it,
                          output_tokens=ot,total_tokens=tt,cached_input_tokens=cached,
                          usage_json=usage_json,seconds=elapsed)
                journal(dest/'raw_responses.jsonl',item)
                valid=study.validate_response(s,reverse.get(raw.strip(),raw),error)
                reason=error or (valid['reason'] if not valid['validator_passed'] else '')
                if not reason and response_status!='completed':
                    reason='ResponseNotCompleted'
                if not reason and (it=='' or ot=='' or tt==''):
                    reason='MissingTokenUsage'
                # Invalid responses are recorded then STOPPED; no fallback or next request.
                delay=extra_fifo=extra_edd=extra_slack=regret=''
                if not reason:
                    delay=study.outcome(s,valid['applied_choice'])['total_delay']
                    ds={m:study.outcome(s,study.choose(s,m))['total_delay'] for m in study.METHODS}
                    extra_fifo,extra_edd,extra_slack=[delay-ds[m] for m in study.METHODS]
                    best=min(study.outcome(s,a)['total_delay'] for a in study.snapshot(s)['waiting'])
                    regret=delay-best
                row=dict(scenario_id=s['scenario_id'],repeat=repeat,variant='original',source='real',
                         model=config['model'],response_model=response_model,prompt=prompt,
                         generation_settings=study.js(config['generation_settings']),raw_response=raw,
                         parsed_choice=valid['parsed_choice'],generation_violation=valid['generation_violation'],
                         validator_passed=int(not reason),applied_choice=valid['applied_choice'] if not reason else '',
                         fallback_used=0,reason=reason,total_delay=delay,extra_fifo=extra_fifo,extra_edd=extra_edd,
                         extra_slack=extra_slack,regret=regret,input_tokens=it,output_tokens=ot,total_tokens=tt,
                         response_seconds=elapsed,api_error=int(bool(error)),retry_count=0,
                         cost_usd=study.token_cost(config,item),cached_input_tokens=cached,usage_json=usage_json)
                study.append(dest/(phase+'_results.csv'),{k:row[k] for k in study.RESULT_FIELDS})
                # Read back from disk to verify persistence before authorizing the next request.
                saved=study.read(dest/(phase+'_results.csv'))
                if saved[-1]['raw_response']!=raw:
                    raise RuntimeError('CSVVerificationFailure')
                print(f'{phase} {summary[phase+"_calls"]}/{1 if phase=="trial" else 90}: '
                      f'{s["scenario_id"]} choice={valid["parsed_choice"]} '
                      f'tokens={tt} seconds={elapsed:.3f} status={reason or "OK"}',flush=True)
                if reason:
                    summary['status']='HALTED'
                    summary['halt_reason']=reason
                    break
                if phase=='basic':
                    rows.append(row)
            if summary['status']=='HALTED':
                break
        if summary['status']!='HALTED':
            summary['status']='TRIAL_PASSED' if trial_only else 'COMPLETED'
            if not trial_only:
                summary['analysis']=analyze(rows,config,scenarios,dest)
    except BaseException as exc:
        summary['status']='INTERRUPTED'
        summary['halt_reason']=type(exc).__name__
        summary['error_details']=safe_exception(exc,client)
        journal(dest/'error_diagnostics.jsonl',dict(stage='postprocessing',**summary['error_details']))
        raise
    finally:
        summary['attempted_calls']=attempts
        summary['finished_utc']=datetime.now(timezone.utc).isoformat()
        (dest/'execution_summary.json').write_text(json.dumps(summary,indent=2),encoding='utf-8')
        print(json.dumps(summary,indent=2),flush=True)
    return summary


def analyze(rows,config,scenarios,dest):
    if len(rows)!=90:
        raise RuntimeError('Full analysis requires 90 successful basic results')
    per=[]
    for s in scenarios:
        group=[r for r in rows if r['scenario_id']==s['scenario_id']]
        per.append(dict(scenario_id=s['scenario_id'],mean_delay=st.mean(r['total_delay'] for r in group),
                        mean_regret=st.mean(r['regret'] for r in group),
                        choices=';'.join(r['applied_choice'] for r in group),
                        choice_varies=len({r['applied_choice'] for r in group})>1,
                        best_choice_rate=st.mean(r['regret']==0 for r in group)))
    study.write(dest/'scenario_analysis.csv',per)
    table=[]
    llm=st.mean(r['mean_delay'] for r in per)
    for method in study.METHODS:
        base=st.mean(study.outcome(s,study.choose(s,method))['total_delay'] for s in scenarios)
        table.append(dict(method=method,mean_total_delay=base,llm_extra_delay=llm-base))
    table.append(dict(method='LLM',mean_total_delay=llm,llm_extra_delay=0))
    study.write(dest/'comparison.csv',table)
    latency=sorted(r['response_seconds'] for r in rows)
    result=dict(mean_delay=llm,mean_regret=st.mean(r['mean_regret'] for r in per),
                max_call_regret=max(r['regret'] for r in rows),varying_scenarios=sum(r['choice_varies'] for r in per),
                best_choice_rate=st.mean(r['regret']==0 for r in rows),
                response_mean_seconds=st.mean(latency),response_median_seconds=st.median(latency),
                response_p95_seconds=latency[85],input_tokens=sum(r['input_tokens'] for r in rows),
                output_tokens=sum(r['output_tokens'] for r in rows),total_tokens=sum(r['total_tokens'] for r in rows),
                cached_input_tokens=sum(r['cached_input_tokens'] for r in rows),
                measured_token_cost_usd=sum(r['cost_usd'] for r in rows),
                cost_note='Official Standard rates times measured usage; not a reconciled invoice; trial excluded')
    study.write(dest/'analysis_summary.csv',[dict(metric=k,value=v) for k,v in result.items()])
    return result



def verify_successful_trial(config):
    folder=DEFAULT/'diagnostic_trial_02'
    summary=json.loads((folder/'execution_summary.json').read_text(encoding='utf-8'))
    frozen=json.loads((folder/'frozen_config.json').read_text(encoding='utf-8'))
    rows=study.read(folder/'trial_results.csv')
    if frozen!=config or summary['status']!='TRIAL_PASSED' or len(rows)!=1:
        raise RuntimeError('Successful trial/configuration verification failed')
    row=rows[0]
    if row['api_error']!='0' or row['validator_passed']!='1' or row['retry_count']!='0':
        raise RuntimeError('Trial was not successful')


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--allow-paid-api',action='store_true')
    p.add_argument('--basic-only',action='store_true',help='90 basic requests only after the verified successful trial')
    p.add_argument('--basic-output',type=Path,help='New basic experiment folder inside results_final')
    p.add_argument('--trial-only',action='store_true',help='One request only; never starts the basic experiment')
    p.add_argument('--trial-output',type=Path,help='New trial-only folder; existing folders are never reused')
    a=p.parse_args()
    if a.trial_only and a.basic_only:
        p.error('--trial-only and --basic-only cannot be combined')
    if a.basic_output and not a.basic_only:
        p.error('--basic-output requires --basic-only')
    if a.trial_output and not a.trial_only:
        p.error('--trial-output requires --trial-only')
    if not a.allow_paid_api:
        p.error('Explicit --allow-paid-api required; no requests made')
    with execution_lock(DEFAULT):
        report,_=audit(DEFAULT)
        if report['real_basic']['completed'] or report['real_basic']['journal']:
            raise RuntimeError('Existing real basic attempts require manual review; no new experiment started')
        config,scenarios=study.load(DEFAULT)
        key=load_key()
        # Brotli 1.0.9 cannot accept httpx2's output_buffer_limit keyword.
        # Avoid compressed responses without changing model/prompt/generation settings.
        client=OpenAI(api_key=key,base_url='https://api.openai.com/v1',max_retries=0,timeout=30.0,
                      default_headers={'Accept-Encoding':'identity'})
        if a.basic_only:
            verify_successful_trial(config)
            dest=a.basic_output or DEFAULT/'basic_experiment_01'
            if not dest.parent.resolve().is_relative_to(DEFAULT.resolve()):
                raise ValueError('Basic output must be a new folder inside results_final')
        elif a.trial_only:
            dest=a.trial_output or DEFAULT/'diagnostic_trial_01'
            if not dest.parent.resolve().is_relative_to(DEFAULT.resolve()):
                raise ValueError('Trial output must be a new folder inside results_final')
        else:
            dest=DEST
        execute(client,config,scenarios,dest,trial_only=a.trial_only,basic_only=a.basic_only)

if __name__=='__main__':
    try:
        main()
    except Exception as exc:
        # Avoid Python's default traceback printing raw exception messages.
        # Include the key from the local file only as a redaction input.
        try:
            redactor=type('Redactor',(),{'api_key':load_key()})()
        except Exception:
            redactor=None
        print(json.dumps(safe_exception(exc,redactor),indent=2),file=sys.stderr)
        sys.exit(1)
