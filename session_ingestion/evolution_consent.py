"""A portable client can opt out of Skill Evolution without disabling Session capture."""


def allows_evolution(session):
    """The whole conversation is ineligible if any uploaded turn opted out."""
    return not any(isinstance(turn, dict) and turn.get("evolution_eligible") is False
                   for turn in session.get("turns") or [])


def eligible_sql(alias=""):
    """Use the projected immutable consent in bounded evidence queries (alias is internal)."""
    prefix = f"{alias}." if alias else ""
    return f"{prefix}meta->>'evolution_eligible' IS DISTINCT FROM 'false'"


# Preserve test archives for Dataset selection and True Replay. A user opt-out,
# unlike a test marker, applies to both learning and validation.
_EVALUATION_PURPOSES = ("internal_test", "test", "evaluation", "replay")


def allows_learning(session):
    purpose = str((session.get("meta") or {}).get("purpose") or "").strip().lower()
    return purpose not in _EVALUATION_PURPOSES and allows_evolution(session)


def learning_sql(alias=""):
    """Apply the same purpose filter before paging and taking batch limits."""
    prefix = f"{alias}." if alias else ""
    return (f"({eligible_sql(alias)} AND lower(btrim(coalesce({prefix}meta->>'purpose',''))) "
            f"NOT IN {_EVALUATION_PURPOSES})")
