import pytest
import yaml
from pydantic import ValidationError

from opfactory import ROOT
from opfactory.models import FactoryProfile, ServiceIntake
from opfactory.models.intake import RouteRef


def test_default_profile_loads_with_placeholders_filled(profile):
    assert profile.backend.grafana.otlp_endpoint.startswith("https://otlp-gateway-prod-example")
    assert set(profile.tiers) == {"tier-1", "tier-2", "tier-3"}


def _profile_data():
    return yaml.safe_load((ROOT / "profiles" / "default.yaml").read_text())


def test_burn_rate_that_can_never_fire_is_rejected(profile):
    data = profile.model_dump()
    data["tiers"]["tier-3"]["latency"]["target"] = 0.9  # 14.4 * 0.1 = 144% errors needed
    with pytest.raises(ValidationError, match="can never fire"):
        FactoryProfile.model_validate(data)


def test_profile_refuses_to_reference_secrets(profile, tmp_path):  # profile fixture sets fake stack env
    data = _profile_data()
    data["backend"]["grafana"]["url"] = "${GRAFANA_SA_TOKEN}"
    path = tmp_path / "p.yaml"
    path.write_text(yaml.safe_dump(data))
    with pytest.raises(ValueError, match="looks like a secret"):
        FactoryProfile.load(path)


def test_contact_point_is_a_secret_reference_not_an_address(profile):
    assert "@" not in profile.contact_point.address_secret


def test_route_parsing():
    assert RouteRef.parse("get /api/x/{id}") == RouteRef(method="GET", path="/api/x/{id}")
    with pytest.raises(ValueError):
        RouteRef.parse("/no-method")


def test_intake_needs_exactly_one_repo_source():
    with pytest.raises(ValidationError):
        ServiceIntake.model_validate({"name": "a", "repo": {}, "owner": "o", "criticality": "tier-2"})


def test_intake_rejects_unknown_keys():
    with pytest.raises(ValidationError):
        ServiceIntake.model_validate({"name": "a", "repo": {"path": "."}, "owner": "o", "criticality": "tier-2",
                                      "ownr": "typo"})


def test_checked_in_intakes_are_valid():
    for path in (ROOT / "services").glob("*/intake.yaml"):
        ServiceIntake.load(path)
