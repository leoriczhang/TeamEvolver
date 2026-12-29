"""Regressions for the compiler contract that OV receives, without model or OV calls."""

import json


def embedded_contract(body):
    """Read the JSON actually embedded in a child Skill or frozen legacy Skill."""
    return json.loads(body.split("```json\n", 1)[1].split("\n```", 1)[0])
