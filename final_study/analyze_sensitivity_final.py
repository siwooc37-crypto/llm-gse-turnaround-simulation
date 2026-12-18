"""Offline analysis of exactly 27 real final-sensitivity results; never sends requests."""
from collections import Counter
import hashlib
import json
import math
import statistics as st
import study
import sensitivity_final as ready


def main():
    plan,scenarios=ready.load_plan()
    folder=ready.PLAN/'real'
    status=json.loads((folder/'execution_summary.json').read_text(encoding='utf-8'))
    rows=study.read(folder/'llm_results.csv')
    expected={j['key'] for j in plan['jobs']}
    assert status['status']=='COMPLETED' and status['lifetime_sends']==27
    assert status['automatic_retries']==0
    assert len(rows)==len({r['job_key'] for r in rows})==27
    assert {r['job_key'] for r in rows}==expected
    assert all(r['source']=='real' and r['validator_passed']=='1' and r['api_error']=='0' and r['reason']=='' for r in rows)
    engine=__import__('sensitivity_ready')
    intents=engine.read_journal(folder/'request_intents.jsonl')
    raw=engine.read_journal(folder/'raw_responses.jsonl')
    assert len(intents)==len(raw)==27
    assert len({r['response_id'] for r in raw})==27
    rawmap={r['key']:r for r in raw}
    jobs={j['key']:j for j in plan['jobs']}
    for r in rows:
        job=jobs[r['job_key']];rr=rawmap[r['job_key']]
        assert r['prompt']==job['prompt']
        assert json.loads(r['generation_settings'])==plan['config']['generation_settings']
        assert r['model']==plan['config']['model'] and r['response_model']==plan['config']['model']
        display=rr['raw'].strip()
        physical=job['reverse'].get(display)
        assert display==r['display_choice'] and physical==r['parsed_choice']==r['applied_choice']
        assert rr['response_status']=='completed'
        assert r['raw_response']==rr['raw']
        s=next(s for s in scenarios if s['scenario_id']==r['scenario_id'])
        delay=study.outcome(s,physical)['total_delay']
        best=min(study.outcome(s,a)['total_delay'] for a in study.snapshot(s)['waiting'])
        assert float(r['total_delay'])==delay and float(r['regret'])==delay-best
        assert int(r['total_tokens'])==int(r['input_tokens'])+int(r['output_tokens'])
        assert int(r['total_tokens'])==rr['total_tokens']
    per=[]
    for sid in ready.IDS:
        for variant in ready.VARIANTS:
            group=sorted([r for r in rows if r['scenario_id']==sid and r['variant']==variant],key=lambda r:int(r['repeat']))
            assert len(group)==3 and [int(r['repeat']) for r in group]==[1,2,3]
            choices=[r['applied_choice'] for r in group]
            per.append(dict(scenario_id=sid,variant=variant,n=3,
                display_responses=';'.join(r['display_choice'] for r in group),
                restored_choices=';'.join(choices),restored_counts=study.js(Counter(choices)),
                mean_total_delay=st.mean(float(r['total_delay']) for r in group),
                mean_regret=st.mean(float(r['regret']) for r in group),
                distinct_choices=len(set(choices)),choice_varies=len(set(choices))>1,
                best_calls=sum(float(r['regret'])==0 for r in group),
                mean_response_seconds=st.mean(float(r['response_seconds']) for r in group),
                input_tokens=sum(int(r['input_tokens']) for r in group),
                output_tokens=sum(int(r['output_tokens']) for r in group),
                token_cost_usd=sum(float(r['cost_usd']) for r in group)))
    conditions=[]
    for variant in ready.VARIANTS:
        groups=[r for r in per if r['variant']==variant]
        calls=[r for r in rows if r['variant']==variant]
        latency=sorted(float(r['response_seconds']) for r in calls)
        conditions.append(dict(variant=variant,scenario_count=3,call_count=9,
            mean_total_delay=st.mean(r['mean_total_delay'] for r in groups),
            mean_regret=st.mean(r['mean_regret'] for r in groups),
            variable_scenarios=sum(r['choice_varies'] for r in groups),
            best_calls=sum(r['best_calls'] for r in groups),
            mean_response_seconds=st.mean(latency),median_response_seconds=st.median(latency),
            p95_response_seconds=latency[math.ceil(.95*len(latency))-1],
            input_tokens=sum(int(r['input_tokens']) for r in calls),
            output_tokens=sum(int(r['output_tokens']) for r in calls),
            total_tokens=sum(int(r['total_tokens']) for r in calls),
            token_cost_usd=sum(float(r['cost_usd']) for r in calls)))
    paired=[]
    for sid in ready.IDS:
        original=next(r for r in per if r['scenario_id']==sid and r['variant']=='original')
        for variant in ready.VARIANTS[1:]:
            changed=next(r for r in per if r['scenario_id']==sid and r['variant']==variant)
            paired.append(dict(scenario_id=sid,variant=variant,
                extra_delay_vs_original=changed['mean_total_delay']-original['mean_total_delay'],
                extra_regret_vs_original=changed['mean_regret']-original['mean_regret'],
                choice_distribution_changed=changed['restored_counts']!=original['restored_counts']))
    before=json.loads((study.ROOT/'verification'/'sensitivity_final_preservation_before.json').read_text(encoding='utf-8'))
    assert all(hashlib.sha256((study.ROOT.parent/p).read_bytes()).hexdigest()==h for p,h in before.items())
    metrics=dict(valid_results=27,scenario_count=3,conditions=3,repeats_per_scenario_condition=3,
        new_sends=27,api_errors=0,automatic_retries=0,basic_experiment_calls=0,additional_trials=0,
        input_tokens=sum(int(r['input_tokens']) for r in rows),
        output_tokens=sum(int(r['output_tokens']) for r in rows),
        total_tokens=sum(int(r['total_tokens']) for r in rows),
        cached_input_tokens=sum(int(r['cached_input_tokens']) for r in rows),
        measured_standard_token_cost_usd=sum(float(r['cost_usd']) for r in rows),
        existing_160_files_unchanged=True,basic_results_hash_unchanged=True,
        scope='Post-hoc exploratory sensitivity of S02/S17/S18; 3 repeats per condition; no general or internal-reasoning causal claim')
    study.write(folder/'scenario_condition_analysis.csv',per)
    study.write(folder/'condition_comparison.csv',conditions)
    study.write(folder/'paired_comparison.csv',paired)
    with (folder/'final_metrics.json').open('x',encoding='utf-8') as f:json.dump(metrics,f,indent=2)
    print(json.dumps(dict(metrics=metrics,scenario_conditions=per,condition_comparison=conditions,paired_comparison=paired),indent=2))
    write_report(folder,per,conditions,paired,metrics)


def write_report(folder,per,conditions,paired,metrics):
    labels={'original':'원본','allowed_reverse':'허용 선택지 역순','id_swap':'표시 ID 교환'}
    text='''# 실제 민감도 실험 27회 결과

기본 실험에서 실패가 관찰된 S02·S17·S18을 사후 선정한 탐색적 분석이다. 시나리오별 원본·허용 선택지 순서만 반전·표시 ID만 교환 조건을 각각3회 실행했다. 총27회 유효 결과이며 기본90회와 별도 저장했다. 추가 시험이나 기본 재실험은 하지 않았다.

## 상황별 실제 선택과 성능

표시ID교환은 A↔D, B↔C다. 아래 선택과 성능은 원래 물리 항공기로 복원한 결과다.

| 상황 | 조건 | 표시 응답 | 원래 ID 선택 | 평균 총 지연(분) | 평균 Regret(분) | 선택 변동 |
|---|---|---|---|---:|---:|---|
'''
    for r in per:
        text+=f"| {r['scenario_id']} | {labels[r['variant']]} | {r['display_responses']} | {r['restored_choices']} | {r['mean_total_delay']:.3f} | {r['mean_regret']:.3f} | {'있음' if r['choice_varies'] else '없음'} |\n"
    text+='''
## 조건별 비교

각 상황의3회 평균을 먼저 계산한 후3개 상황에 동일한 가중치를 줬다. 각 조건의9회 호출은 독립적인 운영 상황9개가 아니다.

| 조건 | 평균 총 지연 | 평균 Regret | 선택변동 상황수 | 최선결과 호출수 | 평균 응답시간(초) | 입력 / 출력 토큰 | 실측 토큰 비용(USD) |
|---|---:|---:|---:|---:|---:|---|---:|
'''
    for r in conditions:
        text+=f"| {labels[r['variant']]} | {r['mean_total_delay']:.3f} | {r['mean_regret']:.3f} | {r['variable_scenarios']}/3 | {r['best_calls']}/9 | {r['mean_response_seconds']:.3f} | {r['input_tokens']} / {r['output_tokens']} | {r['token_cost_usd']:.8f} |\n"
    text+='''
## 원본 조건 대비 변화

| 상황 | 변경 조건 | 평균 Regret 차이(변경−원본) | 관측 선택 분포 변화 |
|---|---|---:|---|
'''
    for r in paired:
        text+=f"| {r['scenario_id']} | {labels[r['variant']]} | {r['extra_regret_vs_original']:+.3f} | {'있음' if r['choice_distribution_changed'] else '없음'} |\n"
    text+=f'''
## 호출·무결성·비용

신규 전송27회, 유효 결과27개, API오류0회, 자동재시도0회다. 각 상황×조건×반복 키와 응답ID가27개씩 고유함을 확인했다. 프롬프트·생성설정·원본응답·역매핑·토큰·시뮬레이션 지연/Regret을 대조했다. 기존160개 파일과 기본90개 결과 해시도 유지됐다.

입력 {metrics['input_tokens']:,}토큰, 출력 {metrics['output_tokens']:,}토큰, 총 {metrics['total_tokens']:,}토큰이다. 공식 Standard 요금과 실제 사용량에 근거한 이번 민감도 토큰 비용은 **${metrics['measured_standard_token_cost_usd']:.8f}**다. 이는 청구서 확정액이 아니며 계정·지역·캐시쓰기 등의 별도 과금은 포함하지 않는다. 과거 기본 실험의 실패 요청 과금 불명 기록은 보존했고 이번 비용에 섞지 않았다.

공식 요금 출처: https://developers.openai.com/api/docs/models/gpt-6-luna

## 해석의 한계

대상은 기본 실험을 본 뒤 실패 사례에서 골랐으므로 전체30개나 실제 공항 상황에 일반화할 수 없다. 각 상황·조건의 표본은3회뿐이며 출력의 확률적 변동과 표기 변경 효과를 정밀하게 분리할 수 없다. 조건순서도 원본→허용역순→ID교환으로 고정되어 시간/호출순서 효과를 배제하지 못한다. 차이는 관측된 탐색적 결과이며 확정적인 인과효과·내부 판단 이유를 입증하지 않는다.

기본 실험의3회 결과와 이번 원본조건3회는 다른 호출 묶음이다. 이번27회 내의 새 원본조건을 비교 기준으로 삼았으며 기본90회에 민감도27회를 합쳐 성능을 재계산하지 않았다. ID교환의 표시 답변만 비교하지 않고 원래 항공기로 복원한 결과를 사용했다.
'''
    with (folder/'RESULTS_REPORT.md').open('x',encoding='utf-8') as f:f.write(text)

if __name__=='__main__':main()
