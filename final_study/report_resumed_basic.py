"""Read completed real basic experiment only; no network or API client."""
import csv
import json
from pathlib import Path
import statistics as st
import math
import study
from verify_before_api import DEFAULT


def main():
    folder=DEFAULT/'resume_basic_01'
    origin=DEFAULT/'basic_experiment_01'
    summary=json.loads((folder/'execution_summary.json').read_text(encoding='utf-8'))
    config,scenarios=study.load(DEFAULT)
    frozen=json.loads((folder/'frozen_config.json').read_text(encoding='utf-8'))
    assert config==frozen and summary['status']=='COMPLETED'
    assert (summary['new_sends'],summary['new_successes'],summary['sensitivity_calls'],summary['automatic_retries'])==(72,72,0,0)
    assert summary['original_files_unchanged']
    preflight=json.loads((folder/'preflight.json').read_text(encoding='utf-8'))
    from resume_basic import hashes
    assert hashes(origin)==preflight['original_hashes']
    rows=study.read(folder/'valid_results.csv')
    expected={(s['scenario_id'],i) for s in scenarios for i in range(1,4)}
    assert len(rows)==90 and {(r['scenario_id'],int(r['repeat'])) for r in rows}==expected
    assert all(r['source']=='real' and r['api_error']=='0' and r['validator_passed']=='1' and r['retry_count']=='0' for r in rows)
    assert not (folder/'trial_results.csv').exists()
    prior_raw=[json.loads(x) for x in (origin/'raw_responses.jsonl').read_text(encoding='utf-8').splitlines()]
    prior_success=[r for r in study.read(origin/'basic_results.csv') if r['api_error']=='0' and r['validator_passed']=='1']
    assert rows[:18]==prior_success
    prior_keys={f"basic:{r['scenario_id']}:{r['repeat']}" for r in prior_success}
    raw=[x for x in prior_raw if x['key'] in prior_keys]+[json.loads(x) for x in (folder/'raw_responses.jsonl').read_text(encoding='utf-8').splitlines()]
    intents=[json.loads(x) for x in (origin/'request_intents.jsonl').read_text(encoding='utf-8').splitlines() if json.loads(x)['key'] in prior_keys]+[json.loads(x) for x in (folder/'request_intents.jsonl').read_text(encoding='utf-8').splitlines()]
    assert len(prior_raw)==19 and len(prior_success)==18
    assert {x['key'] for x in raw}=={x['key'] for x in intents} 
    by_key={x['key']:x for x in raw}
    for r in rows:
        rr=by_key[f"basic:{r['scenario_id']}:{r['repeat']}"]
        assert rr['raw']==r['raw_response'] and str(rr['total_tokens'])==r['total_tokens']
    assert len(intents)==len(raw)==90 and len({x['key'] for x in intents})==90
    assert all(x['response_status']=='completed' and x['response_id'] for x in raw)
    assert len({x['response_id'] for x in raw})==90
    details=[]
    comparisons={m:dict(method=m,delays=[],regrets=[],extra=[],better=0,tied=0,worse=0) for m in study.METHODS}
    for s in scenarios:
        group=[r for r in rows if r['scenario_id']==s['scenario_id']]
        prompt,_=study.prompt_for(s,config,'original')
        assert all(r['prompt']==prompt and json.loads(r['generation_settings'])==config['generation_settings'] for r in group)
        losses={a:study.outcome(s,a)['total_delay'] for a in study.snapshot(s)['waiting']}
        best=min(losses.values())
        for r in group:
            assert r['raw_response'].strip()==r['applied_choice']
            assert float(r['total_delay'])==losses[r['applied_choice']]
            assert float(r['regret'])==float(r['total_delay'])-best
        llm=st.mean(float(r['total_delay']) for r in group)
        details.append(dict(scenario_id=s['scenario_id'],choices=';'.join(r['applied_choice'] for r in group),
                            choice_varies=len({r['applied_choice'] for r in group})>1,
                            mean_delay=llm,mean_regret=llm-best,best_delay=best))
        for m,c in comparisons.items():
            base=losses[study.choose(s,m)]
            diff=llm-base
            c['delays'].append(base); c['extra'].append(diff); c['regrets'].append(base-best)
            c['better' if diff<0 else 'worse' if diff>0 else 'tied']+=1
    table=[]
    for m,c in comparisons.items():
        table.append(dict(method=m,mean_total_delay=st.mean(c['delays']),mean_regret=st.mean(c['regrets']),
                          llm_extra_delay=st.mean(c['extra']),llm_better_scenarios=c['better'],
                          llm_tied_scenarios=c['tied'],llm_worse_scenarios=c['worse']))
    llmmean=st.mean(x['mean_delay'] for x in details)
    regret=st.mean(x['mean_regret'] for x in details)
    lat=sorted(float(r['response_seconds']) for r in rows)
    metrics=dict(scenario_count=30,call_count=90,mean_delay=llmmean,mean_regret=regret,
                 median_scenario_regret=st.median(x['mean_regret'] for x in details),
                 maximum_scenario_mean_regret=max(x['mean_regret'] for x in details),
                 maximum_call_regret=max(float(r['regret']) for r in rows),
                 varying_scenarios=sum(x['choice_varies'] for x in details),
                 best_calls=sum(float(r['regret'])==0 for r in rows),
                 best_call_rate=st.mean(float(r['regret'])==0 for r in rows),
                 average_response_seconds=st.mean(lat),median_response_seconds=st.median(lat),
                 p95_response_seconds=lat[math.ceil(.95*len(lat))-1],
                 input_tokens=sum(int(r['input_tokens']) for r in rows),
                 output_tokens=sum(int(r['output_tokens']) for r in rows),
                 total_tokens=sum(int(r['total_tokens']) for r in rows),
                 cached_input_tokens=sum(int(r['cached_input_tokens']) for r in rows),
                 measured_token_cost_usd=sum(float(r['cost_usd']) for r in rows),
                 models=sorted({r['response_model'] for r in rows}),
                 api_errors_in_valid_results=0,observed_basic_api_failures=1,total_basic_attempts=91,resume_new_sends=72,observed_basic_api_error_rate=1/91,generation_violations=0,validator_rejections=0,fallback_uses=0,retries=0)
    trial=study.read(DEFAULT/'diagnostic_trial_02'/'trial_results.csv')[0]
    metrics['successful_trial_cost_usd']=float(trial['cost_usd'])
    metrics['known_successful_calls_cost_usd']=metrics['measured_token_cost_usd']+float(trial['cost_usd'])
    metrics['unknown_usage_prior_failed_attempts']=3
    metrics['prior_failed_basic_request']={'scenario_id':'S07','repeat':1,'key':'basic:S07:1','server_request_id':None,'server_processing':'UNKNOWN','billing':'UNKNOWN','duplicate_billing_possible':True}
    study.write(folder/'final_scenario_verification.csv',details)
    study.write(folder/'final_comparison.csv',table)
    (folder/'final_metrics.json').write_text(json.dumps(metrics,indent=2),encoding='utf-8')
    print(json.dumps(dict(metrics=metrics,comparisons=table),indent=2))
    lines=['# 실제 기본 실험 결과','',
           '확정된 30개 가상 상황 × 3회 = 실제 기본 호출 90회. 성공한 시험 1회는 본 분석에서 제외했다. 민감도는 실행하지 않았다.',
           '', '| 방법 | 상황당 평균 총 지연(분) | 평균 Regret(분) | LLM 추가 지연(분) |',
           '|---|---:|---:|---:|']
    for c in table:
        lines.append(f"| {c['method']} | {c['mean_total_delay']:.4f} | {c['mean_regret']:.4f} | {c['llm_extra_delay']:+.4f} |")
    lines.append(f'| LLM | {llmmean:.4f} | {regret:.4f} | — |')
    lines += ['',f"선택이 달라진 상황은 {metrics['varying_scenarios']}/30개다. 최선 결과와 같은 호출은 {metrics['best_calls']}/90회다.",
              f"정상 API 응답시간 평균 {st.mean(lat):.3f}초, 중앙값 {st.median(lat):.3f}초, p95 {metrics['p95_response_seconds']:.3f}초.",
              f"입력 {metrics['input_tokens']:,}, 출력 {metrics['output_tokens']:,}, 총 {metrics['total_tokens']:,}토큰. 기본 실측 사용량 기반 비용 ${metrics['measured_token_cost_usd']:.8f}.",
              f"성공한 별도 시험까지 확인 가능한 비용 합계 ${metrics['known_successful_calls_cost_usd']:.8f}. 과거 압축 해제 실패 2건은 사용량이 없어 비용 미확인이다.",
              '', '비용은 고정한 공식 Standard 요금과 실측 토큰 사용량의 계산값으로 청구서 확정액이 아니다. 추가 계정/캐시쓰기/지역 요금은 별도 확인이 필요하다.',
              '', '검증: 90개 고유 요청/응답 ID, 원본 응답·CSV 대응, 동일 프롬프트/생성 설정, 완료 응답, 시뮬레이션 지연/Regret 재계산, 모의/시험 분리, 중복 없음. API 오류·생성 위반·검증 거부·FIFO 대체·재시도 모두 0회.',
              '', '분석 단위는 30개 상황으로 각 상황의 3회 평균을 먼저 계산했다. 단일 GSE 유형·4대 항공기·2대 GSE 합성 모형 및 FIFO 후속 처리 아래의 결과다. 일반 공항 성능이나 LLM의 보편적 우열로 일반화하지 않는다.']
    (folder/'RESULTS_REPORT.md').write_text('\n'.join(lines),encoding='utf-8')

if __name__=='__main__':
    main()
