"""Offline tests: run only this suite; historical *_test.py files may call APIs."""
import contextlib
import io
import json
from pathlib import Path
import socket
import tempfile
import unittest
from unittest.mock import patch
import study
from simulation_original import simulate as legacy_simulate


class StudyTests(unittest.TestCase):
    def test_reference_and_event_order(self):
        study.verify_model()

    def test_legacy_equivalence(self):
        for disruption in ('NORMAL','GSE_RESTRICTION','OVERRUN'):
            for method in study.METHODS:
                original = legacy_simulate(disruption=disruption,priority=method)
                extended = study.simulate(disruption=disruption,priority=method)
                self.assertEqual(original['results'],extended['results'])
                self.assertEqual(original['total_delay'],extended['total_delay'])

    def test_validator_injected_errors(self):
        self.assertEqual(len(study.validation_tests()),9)

    def test_official_rate_cost_and_unknown_usage(self):
        config, _ = study.load(study.ROOT/'results_final')
        item = dict(input_tokens=1000, cached_input_tokens=200, output_tokens=100)
        self.assertAlmostEqual(study.token_cost(config,item),.000132)
        self.assertEqual(study.token_cost(config,dict(input_tokens='',output_tokens='')),'')

    def test_input_validation(self):
        for value in (-1, .5):
            with self.assertRaises(ValueError):
                study.simulate(decision_time=value)

    def test_non_cd_waiting(self):
        s = study.reference()
        mapping = dict(zip('ABCD','CDAB'))
        for a in s['aircraft']:
            a['name'] = mapping[a['name']]
        self.assertEqual(set(study.snapshot(s)['waiting']),set('AB'))
        self.assertEqual(study.outcome(s,'B')['total_delay'],20)

    def test_gate_before_client_creation(self):
        with patch('sys.argv',['study.py','run']), self.assertRaises(SystemExit):
            study.main()
        with patch('sys.argv',['study.py','run','--allow-paid-api','--sensitivity']), self.assertRaises(SystemExit):
            study.main()

    def test_dataset_coverage_and_baselines(self):
        config, scenarios = study.load(study.ROOT/'results_final')
        self.assertEqual(len(scenarios),30)
        self.assertEqual(len({study.digest(s) for s in scenarios}),30)
        tags = set()
        for s in scenarios:
            choices, losses, actual_tags = study.classify(s)
            self.assertEqual(s['tags'],actual_tags)
            tags.update(actual_tags)
            for choice in losses:
                r = study.outcome(s,choice)
                study.invariants(s,r)
        self.assertEqual(len(tags),5)
        rows = study.read(study.ROOT/'results_final'/'baseline_results.csv')
        self.assertEqual(len(rows),120)
        self.assertTrue(all(float(r['regret'])>=0 for r in rows))

    def test_sensitivity_preserves_physical_conditions(self):
        config, scenarios = study.load(study.ROOT/'results_final')
        s = scenarios[0]
        for variant in ('original','reverse','swap'):
            prompt, reverse = study.prompt_for(s,config,variant)
            state = json.loads(prompt.split('Public operating state (list order is fixed):\n')[1].split('\nReply')[0])
            for a in state['aircraft']:
                physical = next(x for x in s['aircraft'] if x['name']==reverse[a['name']])
                self.assertEqual({k:a[k] for k in ('arrival','departure','service')},
                                 {k:physical[k] for k in ('arrival','departure','service')})
            self.assertEqual({reverse[a] for a in state['allowed']},set(study.snapshot(s)['waiting']))

    def test_mock_resume_journal_and_config_integrity(self):
        config, scenarios = study.load(study.ROOT/'results_final')
        with tempfile.TemporaryDirectory() as d:
            folder = Path(d)
            for name in ('experiment_config.json','scenarios.csv'):
                (folder/name).write_bytes((study.ROOT/'results_final'/name).read_bytes())
            with patch.object(socket.socket,'connect',side_effect=AssertionError('NETWORK FORBIDDEN')):
                study.run(folder,mock=True)
                path = folder/'mock'/'llm_results.csv'
                before = path.read_bytes()
                self.assertEqual(len(study.read(path)),90)
                study.run(folder,mock=True)
                self.assertEqual(before,path.read_bytes())
                # Saved raw response recovers a result interrupted before CSV persistence.
                rows = study.read(path)
                path.unlink()
                study.write(path,rows[:-1])
                study.run(folder,mock=True)
                self.assertEqual(len(study.read(path)),90)
                study.analyze(folder,mock=True)
            config['generation_settings']['max_output_tokens'] += 1
            (folder/'experiment_config.json').write_text(study.js(config),encoding='utf-8')
            with self.assertRaises(AssertionError):
                study.run(folder,mock=True)

    def test_ambiguous_inflight_never_reissued(self):
        with tempfile.TemporaryDirectory() as d:
            folder=Path(d)
            for name in ('experiment_config.json','scenarios.csv'):
                (folder/name).write_bytes((study.ROOT/'results_final'/name).read_bytes())
            (folder/'mock').mkdir()
            (folder/'mock'/'pending_call.json').write_text('{}')
            with self.assertRaises(RuntimeError):
                study.run(folder,mock=True)


if __name__=='__main__':
    unittest.main(verbosity=2)
