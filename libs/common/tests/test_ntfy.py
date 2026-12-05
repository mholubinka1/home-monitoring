import traceback
from datetime import timedelta

import pytest
import requests
import responses

from common.ntfy import NtfyClient, NtfyDeliveryError, describe_duration

TOPIC = "home-monitoring-common-ntfy-test"
TOPIC_URL = f"https://ntfy.sh/{TOPIC}"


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


def _logged_text(error: BaseException) -> str:
    """The message and traceback exactly as logger.exception would print them."""
    return "".join(traceback.format_exception(error))


@responses.activate
def test_a_push_ntfy_rejects_is_reported_by_status_without_the_topic() -> None:
    responses.add(responses.POST, TOPIC_URL, status=404)

    with pytest.raises(NtfyDeliveryError) as raised:
        NtfyClient(TOPIC_URL).post("Jobs are overdue.", {})

    assert str(raised.value) == "ntfy push failed: HTTP 404"
    assert TOPIC not in _logged_text(raised.value)


@responses.activate
def test_a_push_that_cannot_reach_ntfy_is_reported_by_kind_without_the_topic() -> None:
    responses.add(
        responses.POST,
        TOPIC_URL,
        body=requests.ConnectionError(f"Max retries exceeded with url: /{TOPIC}"),
    )

    with pytest.raises(NtfyDeliveryError) as raised:
        NtfyClient(TOPIC_URL).post("Jobs are overdue.", {})

    assert str(raised.value) == "ntfy push failed: ConnectionError"
    assert TOPIC not in _logged_text(raised.value)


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
