"""The secret scanner must catch real values, encoded values and token shapes, and never print them."""
import base64

from opfactory import secrets as check_secrets

# Fake values are assembled at runtime so this file itself never looks like a secret.
FAKE_TOKEN = "glc_" + "x1" * 20
FAKE_PLAIN = "not-a-known-shape-" + "7" * 12
ENV = {"GRAFANA_OTLP_INSTANCE_ID": "123456", "GRAFANA_OTLP_TOKEN": FAKE_TOKEN, "MY_API_KEY": FAKE_PLAIN,
       "GRAFANA_URL": "https://example.grafana.net/"}


def run(text):
    return check_secrets.check({"f.txt": text}, check_secrets.needles_from_env(ENV))


def test_clean_text_passes():
    assert run("OTEL_EXPORTER_OTLP_HEADERS comes from the secret store\n") == []


def test_raw_env_value_is_caught_without_a_known_shape():
    problems = run(f"key: {FAKE_PLAIN}\n")
    assert problems and "MY_API_KEY" in problems[0]


def test_base64_basic_auth_pair_is_caught():
    pair = base64.b64encode(f"123456:{FAKE_TOKEN}".encode()).decode()
    assert any("base64 user:token" in p for p in run(f"auth: {pair}\n"))


def test_token_shapes_are_caught_without_env():
    text = "a = " + "sk-ant-" + "z" * 30 + "\n"
    assert check_secrets.check({"f.txt": text}, {}) != []


def test_findings_never_contain_the_value():
    for problem in run(f"{FAKE_PLAIN} {FAKE_TOKEN}\n"):
        assert FAKE_PLAIN not in problem and FAKE_TOKEN not in problem


def test_env_file_itself_is_refused():
    assert check_secrets.check({".env": "A=b\n"}, {}) != []


def test_non_secret_keys_are_not_needles():
    needles = check_secrets.needles_from_env(ENV)
    assert "https://example.grafana.net/" not in needles


def test_redact_removes_values_and_shapes():
    needles = check_secrets.needles_from_env(ENV)
    out = check_secrets.redact(f"token={FAKE_TOKEN} key={FAKE_PLAIN}", needles)
    assert FAKE_TOKEN not in out and FAKE_PLAIN not in out and "REDACTED" in out


def test_env_parser_accepts_both_formats(tmp_path):
    env = tmp_path / ".env"
    env.write_text("A_TOKEN=one\nB_URL: https://x.example:443/otlp\nexport C_KEY = 'three'\n# comment\n")
    assert check_secrets.load_env(env) == {"A_TOKEN": "one", "B_URL": "https://x.example:443/otlp", "C_KEY": "three"}
