"""Offline failure analysis of the frozen 30 situations and 90 valid real results."""
from collections import Counter
import hashlib
import json
from pathlib import Path
import statistics as st
import study
from verify_before_api import DEFAULT

OUT=DEFAULT/'failure_analysis_01'
SOURCE=DEFAULT/'resume_basic_01'/'valid_results.csv'


def ranks(values):
    sorted_values=sorted(values)
    return [st.mean(i+1 for i,v in enumerate(sorted_values) if v==x) for x in values]


def analyze():
    config,scenarios=study.load(DEFAULT)
    rows=study.read(SOURCE)
    expected={(s['scenario_id'],i) for s in scenarios for i in range(1,4)}
    assert len(rows)==90 and {(r['scenario_id'],int(r['repeat'])) for r in rows}==expected
    assert all(r['source']=='real' and r['api_error']=='0' and r['validator_passed']=='1' for r in rows)
    ranking=[];aircraft_rows=[];outcomes=[];alignments=[]
    for s in scenarios:
        sid=s['scenario_id'];t=s['decision_time'];snap=study.snapshot(s)
        waiting=[a for a in s['aircraft'] if a['name'] in snap['waiting']]
        t2=max(t,snap['gse']['GSE2']['available_at'],s['restriction'][1],s['gse_available'][1])
        losses={a['name']:study.outcome(s,a['name'])['total_delay'] for a in waiting}
        best=min(losses.values());gap=max(losses.values())-best
        group=sorted((r for r in rows if r['scenario_id']==sid),key=lambda r:int(r['repeat']))
        prompt,_=study.prompt_for(s,config,'original')
        assert all(r['prompt']==prompt for r in group)
        for r in group:
            assert float(r['total_delay'])==losses[r['applied_choice']]
            assert float(r['regret'])==losses[r['applied_choice']]-best
        choices={m:study.choose(s,m) for m in study.METHODS}
        slacks=[a['departure']-t-a['service'] for a in waiting]
        counts=Counter(r['applied_choice'] for r in group)
        fields=dict(scenario_id=sid,decision_time=t,gse2_busy_until=snap['gse']['GSE2']['available_at'],
                    restriction_start=s['restriction'][0],restriction_end=s['restriction'][1],
                    gse2_next_assignment=t2,gse2_wait=t2-t,
                    waiting_ids=';'.join(a['name'] for a in waiting),
                    llm_choices=';'.join(r['applied_choice'] for r in group),choice_counts=study.js(counts),
                    mean_delay=st.mean(float(r['total_delay']) for r in group),
                    mean_regret=st.mean(float(r['regret']) for r in group),
                    best_choices=';'.join(a for a,v in losses.items() if v==best),best_delay=best,
                    action_loss_gap=gap,bad_calls=sum(float(r['regret'])>0 for r in group),
                    varied=len(counts)>1,
                    fifo=choices['FIFO'],edd=choices['EDD'],slack=choices['SLACK'],
                    rules_agree=len(set(choices.values()))==1,
                    deadline_gap=abs(waiting[0]['departure']-waiting[1]['departure']),
                    service_gap=abs(waiting[0]['service']-waiting[1]['service']),
                    slack_gap=abs(slacks[0]-slacks[1]),minimum_slack=min(slacks),
                    negative_slack_present=min(slacks)<0,tags=';'.join(s['tags']))
        ranking.append(fields)
        for a in s['aircraft']:
            aircraft_rows.append(dict(scenario_id=sid,name=a['name'],status=snap['aircraft'][a['name']],
                arrival=a['arrival'],departure=a['departure'],service=a['service'],
                remaining_to_departure=a['departure']-t,
                start_now_slack=a['departure']-t-a['service'],decision_time=t))
        for choice in losses:
            rr=study.outcome(s,choice)
            for job in rr['results']:
                outcomes.append(dict(scenario_id=sid,first_choice=choice,total_delay=rr['total_delay'],**job))
            # With 2 waiting aircraft and no additional requests, this scheduling identity
            # explains the operational consequence without imputing model reasoning.
            first=next(a for a in waiting if a['name']==choice)
            second=next(a for a in waiting if a['name']!=choice)
            second_job=next(j for j in rr['results'] if j['name']==second['name'])
            assert second_job['start']==min(t+first['service'],t2)
        for r in group:
            selected=r['applied_choice']
            a=next(a for a in waiting if a['name']==selected)
            alignments.append(dict(scenario_id=sid,repeat=r['repeat'],choice=selected,
                fifo_match=selected==choices['FIFO'],edd_match=selected==choices['EDD'],
                slack_match=selected==choices['SLACK'],
                shortest_service_match=a['service']==min(x['service'] for x in waiting),
                first_display_match=selected==waiting[0]['name'],
                earliest_departure_match=a['departure']==min(x['departure'] for x in waiting),
                best_performance=losses[selected]==best))
    ranking.sort(key=lambda r:(-r['mean_regret'],r['scenario_id']))
    for i,r in enumerate(ranking,1):r['rank']=i
    variable=[r for r in ranking if r['varied']];stable=[r for r in ranking if not r['varied']]
    groups=[]
    for name,group in [('varied',variable),('stable',stable),('all',ranking)]:
        groups.append(dict(group=name,n=len(group),scenario_ids=';'.join(sorted(r['scenario_id'] for r in group)),
             mean_regret=st.mean(r['mean_regret'] for r in group),
             rules_agree=sum(r['rules_agree'] for r in group),
             rules_differ=sum(not r['rules_agree'] for r in group),
             negative_slack_present=sum(r['negative_slack_present'] for r in group),
             tied_performance_actions=sum(r['action_loss_gap']==0 for r in group),
             mean_service_gap=st.mean(r['service_gap'] for r in group),
             mean_deadline_gap=st.mean(r['deadline_gap'] for r in group),
             mean_slack_gap=st.mean(r['slack_gap'] for r in group),
             mean_gse2_wait=st.mean(r['gse2_wait'] for r in group)))
    correlations=[]
    for feature in ('deadline_gap','service_gap','slack_gap','minimum_slack','gse2_wait','action_loss_gap'):
        x=[r[feature] for r in ranking];y=[r['mean_regret'] for r in ranking]
        correlations.append(dict(feature=feature,n=30,spearman=st.correlation(ranks(x),ranks(y)),
                            scope='Exploratory scenario-level association; no causal conclusion'))
    alignment_summary={k:sum(r[k] for r in alignments) for k in ('fifo_match','edd_match','slack_match','shortest_service_match','first_display_match','earliest_departure_match','best_performance')}
    OUT.mkdir(exist_ok=False)
    for name,data in [('regret_ranking.csv',ranking),('top5_operating_conditions.csv',[r for r in aircraft_rows if r['scenario_id'] in {x['scenario_id'] for x in ranking[:5]}]),
                      ('aircraft_conditions.csv',aircraft_rows),('counterfactual_job_timings.csv',outcomes),
                      ('choice_alignment.csv',alignments),('variability_groups.csv',groups),('exploratory_correlations.csv',correlations)]:
        study.write(OUT/name,data)
    source_manifest={str(p.relative_to(study.ROOT)):hashlib.sha256(p.read_bytes()).hexdigest() for p in
                     (SOURCE,DEFAULT/'scenarios.csv',DEFAULT/'experiment_config.json',study.ROOT/'study.py',study.ROOT/'simulation.py')}
    summary=dict(top5=ranking[:5],variable_groups=groups,alignment=alignment_summary,
                 correlations=correlations,all_raw_responses_are_single_ids=all(r['raw_response'].strip() in 'ABCD' and len(r['raw_response'].strip())==1 for r in rows),
                 preserved_input_hashes=source_manifest,api_calls=0)
    (OUT/'summary.json').write_text(json.dumps(summary,indent=2),encoding='utf-8')
    print(json.dumps(summary,indent=2))

if __name__=='__main__':analyze()
