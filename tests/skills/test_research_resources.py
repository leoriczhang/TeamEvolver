"""Cloud research resource admission accepts only Ark's public defaults."""

from team_skills.evolution.research_setup import _allowed_environment


def test_ark_base_environment_default_is_accepted():
    assert _allowed_environment({
        "config": {
            "type": "cloud",
            "networking": {"type": "limited"},
            "template_id": "base",
            "spec": "1x",
        }
    })


def test_custom_environment_template_is_not_taken_over():
    assert not _allowed_environment({
        "config": {
            "type": "cloud",
            "networking": {"type": "limited"},
            "template_id": "custom-business-image",
        }
    })
