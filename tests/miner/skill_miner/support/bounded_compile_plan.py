"""Pure TE invariants for staging, full provenance and deterministic assembly."""



from team_miner.skill_miner.bounded_compile_plan import (
    planning_items,
)


def candidate(refs):
    return {
        "name": "return-check",
        "task": "核验退货申请",
        "trigger": "收到申请",
        "inputs": ["申请及原始条款"],
        "outputs": ["核验结果和缺口"],
        "boundary": "仅根据提供的条款",
        "rationale": "同一独立任务",
        "source_refs": refs,
    }


def planning_catalog(method_count=38):
    units = [{
        "id": f"unit-{index}",
        "value": {
            "methods": [{
                "task": f"执行操作流程 {index}", "boundary": "按本条款核验条件", "source_refs": [f"scope-{index}"]
            }],
            "facts": [], "deferred": [],
        },
    } for index in range(method_count)]
    return units, planning_items(units)
