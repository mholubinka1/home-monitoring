from typing import Any, TypeVar

import requests
from pydantic import BaseModel

from octopus_app.common.config import OctopusAPISettings
from octopus_app.common.decorator import retry
from octopus_app.common.http import raise_for_http_error

REQUEST_TIMEOUT_SECONDS = 30

T = TypeVar("T", bound=BaseModel)

OCTOPUS_API_ROOT = "https://api.oegb-kraken.energy/v1/"


class OctopusTransport:
    base_url: str = OCTOPUS_API_ROOT

    def __init__(self, settings: OctopusAPISettings) -> None:
        # Shared across concurrent background job threads (see
        # _run_with_backoff_in_background in main.py) -- one Session for
        # connection reuse, relying on urllib3's own internally-locked
        # connection pool for concurrent GETs. requests.Session doesn't
        # document a blanket thread-safety guarantee, so session state
        # (auth, headers, cookies) must never be mutated after construction;
        # auth is set once here, immediately below, and nowhere else.
        self._session = requests.Session()
        self._session.auth = (settings.api_key, "")

    @retry()
    def get(
        self,
        url: str,
        response_model: type[T],
        params: dict[str, Any] | None = None,
        description: str = "request",
    ) -> T:
        response: requests.Response | None = None
        try:
            response = self._session.get(
                url=url,
                params=params,
                timeout=REQUEST_TIMEOUT_SECONDS,
            )
            response.raise_for_status()
            return response_model.model_validate(response.json())
        except Exception as e:
            raise_for_http_error(response, e, description)
