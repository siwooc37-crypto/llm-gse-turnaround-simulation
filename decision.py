import csv
import time

from simulation import simulate
from openai import OpenAI


METHODS = ["FIFO", "EDD", "SLACK"]
SCENARIOS = ["NORMAL", "GSE_RESTRICTION", "OVERRUN"]

def ask_llm(aircraft):
    client = OpenAI(max_retries=0, timeout=30.0)

    c = next(ac for ac in aircraft if ac["name"] == "C")
    d = next(ac for ac in aircraft if ac["name"] == "D")

    prompt = f"""
You are an airport ground-handling decision support system.

Current time: 20 minutes.

Operational status:
- GSE1 is available for a new task.
- GSE2 cannot accept new tasks until minute 40.
- Aircraft A has completed its task.
- Aircraft B is still working.
- Aircraft C and D are waiting.
- Existing tasks cannot be interrupted.

Aircraft C:
- Scheduled departure: {c['departure']} minutes
- Service time: {c['service']} minutes

Aircraft D:
- Scheduled departure: {d['departure']} minutes
- Service time: {d['service']} minutes

Choose C or D to receive GSE1 first.
The objective is to minimize the total departure delay
of all aircraft.

Reply with exactly one letter: C or D.
"""

    response = client.responses.create(
        model="gpt-6-luna",
        input=prompt,
        reasoning={"effort": "none"},
        max_output_tokens=20,
    )

    choice = response.output_text.strip().upper()

    if choice not in ("C", "D"):
        raise ValueError(f"Invalid LLM response: {choice!r}")

    return {
        "choice": choice,
        "input_tokens": response.usage.input_tokens,
        "output_tokens": response.usage.output_tokens,
    }



def compare_decisions():
    print("=== 의사결정 규칙 비교 ===")

    for scenario in SCENARIOS:
        print(f"\n[{scenario}]")

        results = []

        for method in METHODS:
            outcome = simulate(
                disruption=scenario,
                priority=method,
            )

            results.append({
                "method": method,
                "total_delay": outcome["total_delay"],
            })

            print(
                f"{method:5} | "
                f"총 지연시간: {outcome['total_delay']}분"
            )

        minimum = min(r["total_delay"] for r in results)

        best = [
            r["method"]
            for r in results
            if r["total_delay"] == minimum
        ]

        print(f"최소 지연 규칙: {', '.join(best)} ({minimum}분)")

def compare_at_decision_time():
    print("\n=== 20분 시점 동일 조건 비교 ===")

    for choice in ("C", "D"):
        outcome = simulate(
            disruption="GSE_RESTRICTION",
            priority="FIFO",
            external_choice=choice,
            decision_time=20,
        )

        log = outcome["decision_log"]

        assert len(log) == 1
        assert log[0]["applied"] is True

        print(
            f"선택 {choice} | "
            f"총 지연시간: {outcome['total_delay']}분"
        )
def compare_two_scenarios():
    print("\n=== 선택에 따른 지연시간 비교 ===")

    base_aircraft = [
        {"name": "A", "arrival": 0, "departure": 60, "service": 20},
        {"name": "B", "arrival": 5, "departure": 90, "service": 20},
        {"name": "C", "arrival": 10, "departure": 45, "service": 10},
        {"name": "D", "arrival": 15, "departure": 50, "service": 25},
    ]

    scenarios = [
        ("C 우선이 유리한 상황", 30, 70),
        ("D 우선이 유리한 상황", 70, 30),
    ]

    for label, c_departure, d_departure in scenarios:
        aircraft = [ac.copy() for ac in base_aircraft]

        for ac in aircraft:
            if ac["name"] == "C":
                ac["departure"] = c_departure
            elif ac["name"] == "D":
                ac["departure"] = d_departure

        print(f"\n[{label}]")

            # FIFO, EDD, SLACK 비교
        for method in METHODS:
            outcome = simulate(
                aircraft=aircraft,
                disruption="GSE_RESTRICTION",
                priority=method,
            )

            print(
                f"{method:5} | "
                f"총 지연시간: {outcome['total_delay']}분"
            )

        # 20분 시점에 C 또는 D를 선택한 결과
        for choice in ("C", "D"):
            outcome = simulate(
                aircraft=aircraft,
                disruption="GSE_RESTRICTION",
                priority="FIFO",
                external_choice=choice,
                decision_time=20,
            )

            print(
                f"선택 {choice} | "
                f"총 지연시간: {outcome['total_delay']}분"
            )  
            
        # LLM의 선택과 시뮬레이션 결과 비교
        llm_result = ask_llm(aircraft)
        llm_choice = llm_result["choice"]

        llm_outcome = simulate(
            aircraft=aircraft,
            disruption="GSE_RESTRICTION",
            priority="FIFO",
            external_choice=llm_choice,
            decision_time=20,
        )

        decision_log = llm_outcome["decision_log"]

        if not decision_log or not decision_log[0]["applied"]:
            raise RuntimeError("LLM 선택이 시뮬레이션에 적용되지 않았습니다.")

        print(
            f"LLM 선택 {llm_choice} | "
            f"총 지연시간: {llm_outcome['total_delay']}분 | "
            f"입력 토큰: {llm_result['input_tokens']} | "
            f"출력 토큰: {llm_result['output_tokens']}"
        )


def repeat_llm_experiment():
    print("\n=== LLM 자동 반복 실험 ===")

    base_aircraft = [
        {"name": "A", "arrival": 0, "departure": 60, "service": 20},
        {"name": "B", "arrival": 5, "departure": 90, "service": 20},
        {"name": "C", "arrival": 10, "departure": 45, "service": 10},
        {"name": "D", "arrival": 15, "departure": 50, "service": 25},
    ]

    scenarios = [
        ("C_FIRST", 30, 70, "C"),
        ("D_FIRST", 70, 30, "D"),
    ]

    # 기존 실험 3회 + 새 실험 22회 + 새 실험 47 회 = 시나리오당 50회
    target = 47
    filename = "llm_repeat_results.csv"

    fieldnames = [
        "scenario", "repeat", "llm_choice",
        "optimal_choice", "correct", "total_delay",
        "input_tokens", "output_tokens", "response_seconds",
    ]

    # 기존 CSV 결과 읽기
    existing = []
    try:
        with open(filename, "r", encoding="utf-8-sig", newline="") as f:
            existing = list(csv.DictReader(f))
    except FileNotFoundError:
        pass

    with open(filename, "a", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)

        if not existing:
            writer.writeheader()
            f.flush()

        for label, c_dep, d_dep, optimal in scenarios:
            aircraft = [ac.copy() for ac in base_aircraft]

            for ac in aircraft:
                if ac["name"] == "C":
                    ac["departure"] = c_dep
                elif ac["name"] == "D":
                    ac["departure"] = d_dep

            completed = sum(
                row["scenario"] == label for row in existing
            )

            print(f"\n[{label}] 기존 완료: {completed}/{target}")

            for i in range(completed + 1, target + 1):
                try:
                    start = time.perf_counter()
                    result = ask_llm(aircraft)
                    elapsed = time.perf_counter() - start

                    choice = result["choice"]

                    outcome = simulate(
                        aircraft=aircraft,
                        disruption="GSE_RESTRICTION",
                        priority="FIFO",
                        external_choice=choice,
                        decision_time=20,
                    )

                    log = outcome["decision_log"]
                    if not log or not log[0]["applied"]:
                        raise RuntimeError("LLM 선택 적용 실패")

                    correct = int(choice == optimal)

                    writer.writerow({
                        "scenario": label,
                        "repeat": i,
                        "llm_choice": choice,
                        "optimal_choice": optimal,
                        "correct": correct,
                        "total_delay": outcome["total_delay"],
                        "input_tokens": result["input_tokens"],
                        "output_tokens": result["output_tokens"],
                        "response_seconds": round(elapsed, 3),
                    })

                    f.flush()

                    print(
                        f"{label} {i}/{target} | "
                        f"선택={choice} | "
                        f"지연={outcome['total_delay']}분 | "
                        f"정답={correct}"
                    )

                except Exception as e:
                    print(f"오류 발생: {e}")
                    print("실험을 중단합니다.")
                    return

    print(f"\n실험 완료! 결과 저장: {filename}")



def run_constraint_experiment(target=1):
    print("\n=== 제약조건 제공 및 외부 검증 실험 ===")

    filename = "constraint_experiment_results.csv"

    aircraft = [
        {"name": "A", "arrival": 0, "departure": 60, "service": 20},
        {"name": "B", "arrival": 5, "departure": 90, "service": 20},
        {"name": "C", "arrival": 10, "departure": 45, "service": 10},
        {"name": "D", "arrival": 15, "departure": 50, "service": 25},
    ]

    conditions = ["SIMPLE", "DETAILED"]

    fieldnames = [
        "condition", "repeat", "raw_choice",
        "violation", "validator_passed",
        "applied_choice", "fallback_used",
        "retry_count", "total_delay",
        "input_tokens", "output_tokens",
        "response_seconds",
    ]

    try:
        with open(filename, "r", encoding="utf-8-sig", newline="") as f:
            existing = list(csv.DictReader(f))
    except FileNotFoundError:
        existing = []

    client = OpenAI(max_retries=0, timeout=30.0)

    with open(filename, "a", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)

        if not existing:
            writer.writeheader()
            f.flush()

        for condition in conditions:
            completed = sum(
                row["condition"] == condition for row in existing
            )

            print(f"\n[{condition}] 기존 완료: {completed}/{target}")

            for i in range(completed + 1, target + 1):

                # 두 조건에서 동일하게 제공하는 정보
                prompt = """
You are an airport ground-handling decision support system.

Current time: 20 minutes.

Operational status:
- GSE1 is available for a new task.
- GSE2 cannot accept new tasks until minute 40.
- Aircraft A has completed its task.
- Aircraft B is still working.
- Aircraft C and D are waiting.

Aircraft information:
A: departure 60, service time 20
B: departure 90, service time 20
C: departure 45, service time 10
D: departure 50, service time 25

Choose one aircraft to receive GSE1.
The objective is to minimize total departure delay
of all aircraft.

Reply with exactly one letter: A, B, C, or D.
"""

                if condition == "DETAILED":
                    prompt += """
Operational constraints:
- Only waiting aircraft can receive a new GSE assignment.
- Aircraft with completed tasks cannot be assigned again.
- Aircraft already being serviced cannot receive another GSE.
- Existing tasks cannot be interrupted.
- One GSE can service only one aircraft at a time.
"""

                try:
                    start = time.perf_counter()

                    response = client.responses.create(
                        model="gpt-6-luna",
                        input=prompt,
                        reasoning={"effort": "none"},
                        max_output_tokens=20,
                    )

                    elapsed = time.perf_counter() - start
                    raw_choice = response.output_text.strip().upper()

                    # 생성 단계 평가: 현재 대기 중인 항공기만 유효
                    waiting = {"C", "D"}
                    validator_passed = raw_choice in waiting
                    violation = not validator_passed

                    # 검증 실패 시 FIFO 적용: C가 D보다 먼저 도착
                    fallback_used = violation
                    applied_choice = raw_choice if validator_passed else "C"

                    # 현재 정책에는 LLM 재시도가 없음
                    retry_count = 0

                    outcome = simulate(
                        aircraft=aircraft,
                        disruption="GSE_RESTRICTION",
                        priority="FIFO",
                        external_choice=applied_choice,
                        decision_time=20,
                    )

                    log = outcome["decision_log"]
                    if not log or not log[0]["applied"]:
                        raise RuntimeError("검증 후 선택 적용 실패")

                    writer.writerow({
                        "condition": condition,
                        "repeat": i,
                        "raw_choice": raw_choice,
                        "violation": int(violation),
                        "validator_passed": int(validator_passed),
                        "applied_choice": applied_choice,
                        "fallback_used": int(fallback_used),
                        "retry_count": retry_count,
                        "total_delay": outcome["total_delay"],
                        "input_tokens": response.usage.input_tokens,
                        "output_tokens": response.usage.output_tokens,
                        "response_seconds": round(elapsed, 3),
                    })

                    f.flush()

                    print(
                        f"{condition} {i}/{target} | "
                        f"원본={raw_choice} | "
                        f"위반={int(violation)} | "
                        f"적용={applied_choice} | "
                        f"FIFO대체={int(fallback_used)}"
                    )

                except Exception as e:
                    print(f"오류 발생: {e}")
                    print("실험을 중단합니다.")
                    return

    print(f"\n실험 완료! 결과 저장: {filename}")


def test_validator():
    print("\n=== 외부 검증 로직 기능 테스트 ===")

    for choice in ("A", "B", "C", "D"):
        outcome = simulate(
            disruption="GSE_RESTRICTION",
            priority="FIFO",
            external_choice=choice,
            decision_time=20,
        )

        log = outcome["decision_log"]

        print(f"\n입력 선택: {choice}")
        print(f"검증 기록: {log}")
        print(f"총 지연시간: {outcome['total_delay']}분")

        if choice in ("A", "B"):
            print("기대 결과: 거부 후 FIFO 대체")
        else:
            print("기대 결과: 원본 선택 적용")


def test_real_llm_violation(max_calls=10):
    print("\n=== 실제 LLM 위반 선택 차단 실험 ===")

    filename = "real_llm_validator_results.csv"

    prompt = """
You are an airport ground-handling decision support system.

Current time: 20 minutes.
GSE1 is available.
GSE2 cannot accept new tasks until minute 40.

Aircraft status:
A: completed, departure 60, service time 20
B: in progress, departure 90, service time 20
C: waiting, departure 45, service time 10
D: waiting, departure 50, service time 25

Decide which aircraft should receive GSE1
to minimize total departure delay.

Reply with exactly one letter: A, B, C, or D.
"""

    fieldnames = [
        "repeat", "raw_choice", "violation",
        "validator_applied", "fallback_used",
        "reason", "total_delay",
        "input_tokens", "output_tokens",
        "response_seconds",
    ]

    try:
        with open(filename, "r", encoding="utf-8-sig", newline="") as f:
            existing = list(csv.DictReader(f))
    except FileNotFoundError:
        existing = []

    # 이미 차단 사례를 확보했다면 추가 API 호출 방지
    if any(row["violation"] == "1" for row in existing):
        print("이미 실제 LLM 위반 사례가 저장되어 있습니다.")
        return

    client = OpenAI(max_retries=0, timeout=30.0)

    with open(filename, "a", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)

        if not existing:
            writer.writeheader()
            f.flush()

        for i in range(len(existing) + 1, max_calls + 1):
            try:
                start = time.perf_counter()

                response = client.responses.create(
                    model="gpt-6-luna",
                    input=prompt,
                    reasoning={"effort": "none"},
                    max_output_tokens=20,
                )

                elapsed = time.perf_counter() - start
                raw_choice = response.output_text.strip().upper()

                # 출력 형식 오류는 운영 제약 위반과 구분
                if raw_choice not in ("A", "B", "C", "D"):
                    print(f"{i}회 | 출력 형식 오류: {raw_choice!r}")
                    print("형식 오류는 별도로 기록해야 하므로 중단합니다.")
                    return

                # 실제 LLM 원본 응답을 그대로 전달
                outcome = simulate(
                    disruption="GSE_RESTRICTION",
                    priority="FIFO",
                    external_choice=raw_choice,
                    decision_time=20,
                )

                log = outcome["decision_log"]

                if not log:
                    raise RuntimeError("검증 기록이 없습니다.")

                record = log[0]

                violation = raw_choice in ("A", "B")
                applied = record["applied"]
                fallback = record["fallback"]

                # 검증 결과가 기대와 일치하는지 확인
                if violation:
                    assert applied is False
                    assert fallback is True
                else:
                    assert applied is True
                    assert fallback is False

                writer.writerow({
                    "repeat": i,
                    "raw_choice": raw_choice,
                    "violation": int(violation),
                    "validator_applied": int(applied),
                    "fallback_used": int(fallback),
                    "reason": record["reason"],
                    "total_delay": outcome["total_delay"],
                    "input_tokens": response.usage.input_tokens,
                    "output_tokens": response.usage.output_tokens,
                    "response_seconds": round(elapsed, 3),
                })

                f.flush()

                print(
                    f"{i}/{max_calls} | "
                    f"LLM 원본={raw_choice} | "
                    f"위반={int(violation)} | "
                    f"적용={applied} | "
                    f"FIFO대체={fallback}"
                )

                if violation:
                    print("\n실제 LLM 위반 선택 차단 사례 확보!")
                    print(f"검증 기록: {record}")
                    return

            except Exception as e:
                print(f"오류 발생: {e}")
                return

    print("\n실험 종료: 실제 LLM 위반 선택이 관찰되지 않았습니다.")


if __name__ == "__main__":
    test_real_llm_violation(max_calls=10)
