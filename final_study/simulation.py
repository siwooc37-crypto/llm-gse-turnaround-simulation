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
    restriction=(10, 40),
    gse_available=(0, 0),
    before_decision=False,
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

    # Integer-minute model inherited from the original dispatcher.
    if len(aircraft) != 4 or {a['name'] for a in aircraft} != set('ABCD'):
        raise ValueError('Exactly aircraft A, B, C, D required')
    values = [decision_time, *restriction, *gse_available]
    values += [a[k] for a in aircraft for k in ('arrival', 'departure', 'service')]
    if any(not isinstance(v, int) or v < 0 for v in values):
        raise ValueError('Nonnegative integer minutes required')
    if any(a['service'] <= 0 or a['departure'] < a['arrival'] for a in aircraft):
        raise ValueError('Invalid aircraft timing')
    if restriction[1] < restriction[0]:
        raise ValueError('Invalid restriction interval')
    env = simpy.Environment()
    event_log = []
    decision_snapshot = {}
    def log(event, name='', gse=''):
        event_log.append(dict(time=env.now, aircraft_id=name, gse_id=gse,
                              event=event, sequence=len(event_log) + 1))

    gse_free = dict(zip(("GSE1", "GSE2"), gse_available))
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
            and restriction[0] <= env.now < restriction[1]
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
            log("external_decision", external_choice)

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
        log('work_end', ac['name'], gse)
        log('gse_release', ac['name'], gse)

        results.append({
            "name": ac["name"],
            "gse": gse,
            "start": start,
            "finish": finish,
            "delay": max(0, finish - ac["departure"]),
        })

    def dispatcher():
        while len(results) < len(aircraft):
            # Work timeouts scheduled earlier execute before this tick.
            # Complete/release -> restriction boundaries -> arrival/request -> snapshot -> assign.
            if disruption == 'GSE_RESTRICTION':
                if env.now == restriction[0]:
                    log('restriction_start', gse='GSE2')
                if env.now == restriction[1]:
                    log('restriction_end', gse='GSE2')
            for ac in aircraft:
                if ac['arrival'] == env.now:
                    log('arrival', ac['name'])
                    log('request', ac['name'])
            waiting = [
                ac for ac in aircraft
                if ac["arrival"] <= env.now
                and ac["name"] not in assigned
            ]

            for ac in waiting:
                status[ac["name"]] = "waiting"

            if env.now == decision_time:
                decision_snapshot.update(time=env.now, aircraft=status.copy(),
                    waiting=[a['name'] for a in waiting],
                    gse={g: dict(available=is_available(g), busy=gse_free[g] > env.now,
                                 available_at=gse_free[g]) for g in gse_free})
                if before_decision:
                    return
            for gse in ("GSE1", "GSE2"):
                if not waiting:
                    break

                if not is_available(gse):
                    continue

                selected = choose(waiting)
                waiting.remove(selected)

                assigned.add(selected["name"])
                status[selected["name"]] = "working"

                log('assignment', selected['name'], gse)
                log('gse_occupy', selected['name'], gse)
                log('work_start', selected['name'], gse)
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
    if before_decision:
        return decision_snapshot

    results.sort(key=lambda r: r["name"])

    return {
        "event_log": event_log,
        "decision_snapshot": decision_snapshot,
        "results": results,
        "total_delay": sum(r["delay"] for r in results),
        "average_delay": (
            sum(r["delay"] for r in results) / len(results)
            if results else 0
        ),
        "decision_log": decision_log,
    }

