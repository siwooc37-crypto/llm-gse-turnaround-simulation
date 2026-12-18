# 항공기 Turnaround 돌발상황에서 LLM 기반 GSE 배정 의사결정의 효과

산업공학종합설계 프로젝트의 코드와 실험 결과입니다. 항공기 4대가 같은 종류의 지상조업 장비(GSE) 2대를 나눠 쓰는 가상 환경을 SimPy로 시뮬레이션하고, 장비 1대가 비었을 때 기다리는 두 항공기 중 누구를 먼저 처리할지를 FIFO·EDD·SLACK 규칙과 LLM(OpenAI API)으로 비교했습니다.

모든 운영 데이터는 연구자가 설정한 가상 데이터입니다.

## 폴더 구성

| 위치 | 내용 | 관련 보고서 |
| --- | --- | --- |
| `simulation.py` | SimPy 시뮬레이터 (항공기 4대, GSE 2대, 돌발상황, FIFO·EDD·SLACK, 외부 선택 적용) | 2차 |
| `decision.py` | 2차 실험 전체: 규칙 비교, C_FIRST·D_FIRST 반복 호출, SIMPLE·DETAILED 프롬프트 비교, 검증기 시험 | 2차 |
| `llm_repeat_results.csv` | C_FIRST·D_FIRST 반복 호출 결과 | 2차 |
| `constraint_experiment_results.csv` | SIMPLE·DETAILED 각 20회 결과 | 2차 |
| `real_llm_validator_results.csv` | 실제 LLM 응답 10회의 검증기 통과 결과 | 2차 |
| `final_study/` | 3차(최종) 실험 코드와 결과 | 3차 |

### final_study 안의 주요 파일

| 파일 | 역할 |
| --- | --- |
| `simulation.py` | 3차용으로 확장한 시뮬레이터 (제한 구간·초기 가용 시각 매개변수화, 이벤트 로그 기록) |
| `simulation_original.py` | 루트 `simulation.py`의 보존본. `test_study.py`가 확장본과 결과가 같은지 비교할 때 사용 |
| `study.py` | 시나리오 생성·선정, 규칙과 최선 기준 계산, 검증기, 분석 |
| `approved_live_run.py`, `resume_basic.py` | 기본 실험(30개 상황 × 3회) API 호출과 중단 후 재개 |
| `sensitivity_ready.py`, `sensitivity_final.py`, `analyze_sensitivity_final.py` | 항공기 ID·선택지 순서 민감도 실험 27회와 분석 |
| `report_resumed_basic.py` | 기본 실험 90회의 최종 집계 |
| `analyze_failure_conditions.py`, `write_failure_report.py` | 손실이 큰 상황 분석 |
| `verify_before_api.py` | API 호출 전 점검과 실행 잠금 |
| `test_study.py` | 네트워크 없이 실행하는 자동 테스트 |

### final_study/results_final 안의 결과

| 위치 | 내용 |
| --- | --- |
| `scenarios.csv` | 30개 평가 상황(S01~S30)의 입력값 |
| `baseline_results.csv` | 30개 상황 × FIFO·EDD·SLACK·BEST 결과 |
| `event_log.csv` | 작업 시작·종료, GSE 가용·제한 이벤트 기록 |
| `experiment_config.json` | 모델 ID, 원문 프롬프트, 생성 설정, 시드, 코드·상황 해시 |
| `validation_tests.csv` | 검증기 기능 시험 9건 (잘못된 ID, 형식 오류, API 오류 등) |
| `basic_experiment_01/` | 기본 실험 첫 실행. 19번째 호출에서 연결 오류로 중단 |
| `resume_basic_01/` | 기본 실험 재개와 최종 90회 결과 (`valid_results.csv`, `final_metrics.json`) |
| `diagnostic_trial_02/` | 본 실험 전 API 설정 확인 호출 1회. `report_resumed_basic.py`가 읽음 |
| `sensitivity_prepared_01/` | 민감도 실험 호출 계획. `sensitivity_ready.py`가 읽음 |
| `sensitivity_final_02/real/` | 민감도 실험 27회 결과 |
| `failure_analysis_01/` | Regret이 큰 상황 순위와 상위 5개 분석 |

## 3차 실험 요약

- 시드 20261116으로 후보 상황 800개를 생성하고, 다섯 가지 평가 특성을 대표하는 상황을 먼저 확보한 뒤 후보 생성 순서대로 채워 30개를 확정했습니다. 30개 중 세 규칙이 모두 같은 항공기를 고른 상황은 14개, 하나 이상 다른 상황은 16개입니다.
- 모든 상황은 결정 시점에 항공기 2대가 대기하고 GSE1만 새 작업을 받을 수 있도록 설정했습니다.
- Regret = 선택한 행동의 총 지연 − 두 행동 중 최소 총 지연. LLM은 상황마다 3회 호출해 먼저 평균하고, 30개 상황을 같은 비중으로 집계했습니다.

| 방법 | 평균 총 출발 지연 | 평균 Regret |
| --- | ---: | ---: |
| FIFO | 14.53분 | 3.17분 |
| EDD | 11.43분 | 0.07분 |
| SLACK | 11.37분 | 0.00분 |
| LLM | 14.01분 | 2.64분 |

- 30개 중 18개 상황에서 같은 입력에 대한 3번의 선택이 달랐습니다.
- LLM 호출: 91번 시도 중 유효 응답 90건. 응답시간 평균 1.48초, 중앙값 1.19초, p95 3.73초. API 응답시간은 시뮬레이션 지연에 더하지 않았습니다.
- 민감도 실험(S02·S17·S18 × 원본·선택지 순서 반전·ID 교환 × 3회 = 27회)은 실패 사례를 사후에 골라 조건당 3회만 실행한 탐색적 분석입니다.

## 실행 방법

프로젝트 루트에서 실행합니다. Python 3.12, `final_study/requirements.txt`의 패키지가 필요합니다.

```powershell
python -m unittest discover -s final_study -p test_study.py -v
```

이 테스트는 API를 호출하지 않습니다. 확장 시뮬레이터가 원본과 같은 결과를 내는지, 검증기가 잘못된 입력을 거부하는지 등을 확인합니다.

API를 호출하는 스크립트(`decision.py`, `approved_live_run.py`, `resume_basic.py`, `sensitivity_final.py`)는 실행 시 비용이 발생합니다. API 키는 환경변수 `OPENAI_API_KEY`로만 전달하고, 코드나 파일에 적지 않습니다. 결과 폴더가 이미 있으면 덮어쓰기를 거부하므로, 다시 실행할 때는 새 폴더를 지정해야 합니다.

## 알려진 한계

- 가상 데이터, 항공기 4대·GSE 2대·작업 1종류의 단순화된 모형입니다. 실제 공항 운영에 일반화할 수 없습니다.
- 이번 30개 상황에서는 SLACK이 모든 상황에서 최선이었으므로, 결과는 이 시나리오 구성의 특성을 고려해 해석해야 합니다.
- 3차 보고서의 결과표는 원본 응답에서 자동 생성하지 않았습니다. 실패 사례 표(5장)와 민감도 표(6장)의 "원본" 값은 서로 다른 호출에서 나온 것입니다.
- 2차 C_FIRST·D_FIRST 실험은 보고서에서 상황당 50회로 집계했으나, `llm_repeat_results.csv`에는 상황당 47회가 기록되어 있습니다. 나머지 3회는 이 파일보다 먼저 실행한 호출로, 원본 기록이 이 폴더에 포함되어 있지 않습니다.
- 직접 계산(두 행동 모두 시뮬레이션) 기준과 무작위 선택 기준과의 비교는 수행하지 않았습니다.
