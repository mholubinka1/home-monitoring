"""octopus-app reads an optional ntfy section for its Outage Alert (spec:
feature-outage-alert, issue #888). The Tick wiring itself is tested in
libs/common's test_build_tick (issue #892)."""

from octopus_app.common.config import ApplicationSettings

TOPIC_URL = "https://ntfy.sh/home-monitoring-octopus-outage-test"
CONFIG = {
    "octopus": {"account_number": "A-1234ABCD", "api_key": "sk_live_test"},
    "mariadb": {
        "host": "localhost",
        "port": 3306,
        "database": "octopus",
        "username": "test",
        "password": "test",
    },
    "data_refresh": {"refresh_interval_hours": 1, "retention_days": 45},
}


def test_settings_without_an_ntfy_section_have_no_ntfy() -> None:
    assert ApplicationSettings.model_validate(CONFIG).ntfy is None


def test_settings_read_the_ntfy_topic_and_quiet_hours() -> None:
    config = {
        **CONFIG,
        "ntfy": {
            "topic_url": TOPIC_URL,
            "quiet_hours": {"start": "23:00", "end": "07:00"},
        },
    }

    ntfy = ApplicationSettings.model_validate(config).ntfy

    assert ntfy is not None
    assert ntfy.topic_url == TOPIC_URL
    assert ntfy.quiet_hours.start.hour == 23
