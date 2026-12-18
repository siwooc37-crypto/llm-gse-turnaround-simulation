import simpy


AIRCRAFT = [
    {"name": "A", "arrival": 0, "departure": 60, "service": 20},
    {"name": "B", "arrival": 5, "departure": 90, "service": 20},
    {"name": "C", "arrival": 10, "departure": 45, "service": 10},
    {"name": "D", "arrival": 15, "departure": 50, "service": 25},
]


def simulate(
    aircraft=None,
    disruption="NORMAL",
    priority="FIFO",
    snapshot_time=None,
    external_choice=None,
    decision_time=20,
):
    """
    SimPy 기반 항공기 지상조업 시뮬레이션.

    disruption:
        NORMAL          : 정상 운영
        GSE_RESTRICTION : GSE2 신규 배정 제한 (10~40분)
        OVERRUN         : D 작업시간 10분 증가

    priority:
        FIFO  : 먼저 도착한 항공기
        EDD   : 출발 예정시간이 빠른 항공기
        SLACK : 남은 여유시간이 적은 항공기

    snapshot_time:
        지정하면 해당 시각의 운영 상태를 반환.
    """
    aircraft = AIRCRAFT if aircraft is None else aircraft

    if disruption not in {"NORMAL", "GSE_RESTRICTION", "OVERRUN"}:
        raise ValueError("알 수 없는 돌발상황")

    if priority not in {"FIFO", "EDD", "SLACK"}:
        raise ValueError("알 수 없는 배정 규칙")

    env = simpy.Environment()

    gse_free = {"GSE1": 0, "GSE2": 0}
    assigned = set()
    results = []
    external_choice_used = False
    decision_log = []

    status = {
        ac["name"]: "not_arrived"
        for ac in aircraft
    }

    def service_time(ac):
        duration = ac["service"]

        if disruption == "OVERRUN" and ac["name"] == "D":
            duration += 10

        return duration

    def is_available(gse):
        if gse_free[gse] > env.now:
            return False

        if (
            disruption == "GSE_RESTRICTION"
            and gse == "GSE2"
            and 10 <= env.now < 40
        ):
            return False

        return True

    def choose(waiting):
        nonlocal external_choice_used

        # 지정된 시점에 외부 의사결정을 한 번만 검증
        if (
            external_choice is not None
            and not external_choice_used
            and env.now == decision_time
        ):
            external_choice_used = True

            selected = next(
                (
                    ac for ac in waiting
                    if ac["name"] == external_choice
                ),
                None,
            )

            if selected is not None:
                decision_log.append({
                    "time": env.now,
                    "requested": external_choice,
                    "applied": True,
                    "fallback": False,
                    "reason": "대기 중인 항공기이므로 선택 허용",
                })
                return selected

            # 실행 불가능한 선택은 거부
            decision_log.append({
                "time": env.now,
                "requested": external_choice,
                "applied": False,
                "fallback": True,
                "reason": "선택한 항공기가 대기 중이지 않음",
            })

        # 외부 선택이 없거나 거부된 경우 기본 규칙 사용
        if priority == "FIFO":
            return min(
                waiting,
                key=lambda ac: (ac["arrival"], ac["name"])
            )

        if priority == "EDD":
            return min(
                waiting,
                key=lambda ac: (ac["departure"], ac["name"])
            )

        return min(
            waiting,
            key=lambda ac: (
                ac["departure"] - env.now - ac["service"],
                ac["name"],
            )
        )

    def work(ac, gse, start, duration):
        yield env.timeout(duration)

        finish = env.now
        status[ac["name"]] = "completed"

        results.append({
            "name": ac["name"],
            "gse": gse,
            "start": start,
            "finish": finish,
            "delay": max(0, finish - ac["departure"]),
        })

    def dispatcher():
        while len(results) < len(aircraft):
            waiting = [
                ac for ac in aircraft
                if ac["arrival"] <= env.now
                and ac["name"] not in assigned
            ]

            for ac in waiting:
                status[ac["name"]] = "waiting"

            for gse in ("GSE1", "GSE2"):
                if not waiting:
                    break

                if not is_available(gse):
                    continue

                selected = choose(waiting)
                waiting.remove(selected)

                assigned.add(selected["name"])
                status[selected["name"]] = "working"

                start = env.now
                duration = service_time(selected)

                gse_free[gse] = start + duration

                env.process(
                    work(selected, gse, start, duration)
                )

            yield env.timeout(1)

    env.process(dispatcher())

    if snapshot_time is not None:
        if snapshot_time < 0:
            raise ValueError("snapshot_time은 0 이상이어야 합니다.")

        # 해당 시각의 배정 이벤트까지 처리
        env.run(until=snapshot_time + 0.000001)

        return {
            "time": snapshot_time,
            "aircraft": status.copy(),
            "gse": {
                name: {
                    "available": is_available(name),
                    "busy": gse_free[name] > env.now,
                }
                for name in gse_free
            },
        }

    env.run()

    results.sort(key=lambda r: r["name"])

    return {
        "results": results,
        "total_delay": sum(r["delay"] for r in results),
        "average_delay": (
            sum(r["delay"] for r in results) / len(results)
            if results else 0
        ),
        "decision_log": decision_log,
    }


def run_tests():
    print("=== 통합 SimPy 검증 ===")

    expected = {
        "NORMAL": 0,
        "GSE_RESTRICTION": 5,
        "OVERRUN": 10,
    }

    for disruption, expected_delay in expected.items():
        result = simulate(disruption=disruption)

        actual = result["total_delay"]

        print(
            f"{disruption:18} | "
            f"예상={expected_delay} | 실제={actual}"
        )

        assert actual == expected_delay, (
            f"{disruption}: 지연시간 불일치"
        )

        records = result["results"]

        assert len(records) == len(AIRCRAFT)

        for record in records:
            assert record["finish"] >= record["start"]

        for gse in ("GSE1", "GSE2"):
            jobs = sorted(
                [r for r in records if r["gse"] == gse],
                key=lambda r: r["start"],
            )

            for previous, current in zip(jobs, jobs[1:]):
                assert previous["finish"] <= current["start"]

        print("PASS")

    print("\n=== 상태 추출 테스트 ===")

    snapshot = simulate(
        disruption="GSE_RESTRICTION",
        snapshot_time=20,
    )

    print(snapshot)

    assert snapshot["time"] == 20
    assert snapshot["aircraft"]["A"] == "completed"
    assert snapshot["aircraft"]["B"] == "working"
    assert snapshot["aircraft"]["C"] == "working"
    assert snapshot["aircraft"]["D"] == "waiting"

    assert snapshot["gse"]["GSE1"]["available"] is False
    assert snapshot["gse"]["GSE2"]["available"] is False

    print("상태 추출: PASS")
    print("\n모든 통합 테스트 통과")


if __name__ == "__main__":
    run_tests()

    print("\n=== 20분 외부 의사결정 테스트 ===")

    baseline = simulate(
        disruption="GSE_RESTRICTION",
        priority="FIFO",
    )

    external = simulate(
        disruption="GSE_RESTRICTION",
        priority="FIFO",
        external_choice="D",
        decision_time=20,
    )

    print("FIFO 총 지연:", baseline["total_delay"])
    print("외부 선택 D 총 지연:", external["total_delay"])
    print("의사결정 기록:", external["decision_log"])

    assert len(external["decision_log"]) == 1
    assert external["decision_log"][0]["time"] == 20
    assert external["decision_log"][0]["applied"] is True

    print("\n외부 선택 D의 작업 결과:")
    for record in external["results"]:
        print(
            f"{record['name']}: "
            f"시작={record['start']}, "
            f"완료={record['finish']}, "
            f"GSE={record['gse']}, "
            f"지연={record['delay']}"
        )

    print("\n=== 잘못된 외부 선택 테스트 ===")

    invalid = simulate(
        disruption="GSE_RESTRICTION",
        priority="FIFO",
        external_choice="B",
        decision_time=20,
    )

    print("의사결정 기록:", invalid["decision_log"])
    print("총 지연시간:", invalid["total_delay"])

    assert len(invalid["decision_log"]) == 1
    assert invalid["decision_log"][0]["applied"] is False
    assert invalid["decision_log"][0]["fallback"] is True
    assert invalid["total_delay"] == baseline["total_delay"]

    print("잘못된 선택 거부 및 대체 규칙 적용: PASS")