from datetime import timedelta

import pytest
import requests
import responses

from common.ntfy import NtfyClient, describe_duration

TOPIC_URL = "https://ntfy.sh/home-monitoring-common-ntfy-test"


@responses.activate
def test_a_message_is_posted_to_the_topic_as_plain_text_with_its_headers() -> None:
    responses.add(responses.POST, TOPIC_URL, status=200)

    NtfyClient(TOPIC_URL).post(
        "Jobs are overdue.", {"Title": "octopus-app: jobs overdue", "Priority": "high"}
    )

    request = responses.calls[0].request
    assert request.url == TOPIC_URL
    assert request.body == b"Jobs are overdue."
    assert request.headers["Title"] == "octopus-app: jobs overdue"
    assert request.headers["Priority"] == "high"


@responses.activate
def test_a_delivery_error_from_ntfy_is_raised() -> None:
    responses.add(responses.POST, TOPIC_URL, status=500)

    with pytest.raises(requests.HTTPError):
        NtfyClient(TOPIC_URL).post("Jobs are overdue.", {})


@pytest.mark.parametrize(
    ("duration", "text"),
    [
        (timedelta(minutes=1), "1 minute"),
        (timedelta(minutes=119), "119 minutes"),
        (timedelta(hours=2), "2 hours 0 minutes"),
        (timedelta(hours=3, minutes=1), "3 hours 1 minute"),
        (timedelta(hours=48), "2 days 0 hours"),
        (timedelta(days=3, hours=1), "3 days 1 hour"),
    ],
)
def test_describe_duration_reads_naturally_at_each_scale(
    duration: timedelta, text: str
) -> None:
    assert describe_duration(duration) == text
