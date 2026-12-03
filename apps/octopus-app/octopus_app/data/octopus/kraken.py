from datetime import date
from typing import Any, TypeVar

import requests
from pydantic import BaseModel, Field

from octopus_app.common.config import OctopusAPISettings
from octopus_app.common.decorator import retry
from octopus_app.common.exceptions import APIError
from octopus_app.common.http import raise_for_http_error
from octopus_app.data.octopus.model import BillingPeriod
from octopus_app.data.octopus.transport import OCTOPUS_API_ROOT

REQUEST_TIMEOUT_SECONDS = 30

T = TypeVar("T", bound=BaseModel)


class ObtainKrakenTokenData(BaseModel):
    token: str


class ObtainKrakenTokenPayload(BaseModel):
    obtainKrakenToken: ObtainKrakenTokenData


class ObtainKrakenTokenResponse(BaseModel):
    data: ObtainKrakenTokenPayload


class BillingOptionsData(BaseModel):
    period_start: date = Field(alias="currentBillingPeriodStartDate")
    period_end: date | None = Field(alias="currentBillingPeriodEndDate")
    is_fixed: bool = Field(alias="isFixed")


class AccountPayload(BaseModel):
    billingOptions: BillingOptionsData


class BillingOptionsPayload(BaseModel):
    account: AccountPayload


class BillingOptionsResponse(BaseModel):
    data: BillingOptionsPayload


OBTAIN_KRAKEN_JWT_MUTATION = """
mutation obtainKrakenToken($input: ObtainJSONWebTokenInput!) {
  obtainKrakenToken(input: $input) {
    token
  }
}
"""

BILLING_OPTIONS_QUERY = """
query billingOptions($accountNumber: String!) {
  account(accountNumber: $accountNumber) {
    billingOptions {
      currentBillingPeriodStartDate
      currentBillingPeriodEndDate
      isFixed
    }
  }
}
"""


class KrakenTransport:
    base_url: str = OCTOPUS_API_ROOT + "graphql/"

    @retry()
    def post(
        self,
        query: str,
        variables: dict[str, Any],
        response_model: type[T],
        description: str = "request",
        token: str | None = None,
    ) -> T:
        response: requests.Response | None = None
        try:
            headers = {"Authorization": f"JWT {token}"} if token else {}
            response = requests.post(
                url=self.base_url,
                json={"query": query, "variables": variables},
                headers=headers,
                timeout=REQUEST_TIMEOUT_SECONDS,
            )
            response.raise_for_status()
            body = response.json()
            if "errors" in body:
                raise APIError(body["errors"])
            return response_model.model_validate(body)
        except APIError:
            raise
        except Exception as e:
            raise_for_http_error(response, e, description)


class BillingPeriodClient:
    def __init__(
        self, settings: OctopusAPISettings, transport: KrakenTransport
    ) -> None:
        self._account_number = settings.account_number
        self._api_key = settings.api_key
        self._transport = transport

    def get_current_billing_period(self) -> BillingPeriod:
        token = self._mint_token()
        billing_options = self._transport.post(
            BILLING_OPTIONS_QUERY,
            {"accountNumber": self._account_number},
            BillingOptionsResponse,
            description="fetch billing period",
            token=token,
        ).data.account.billingOptions

        return BillingPeriod.from_billing_options(
            billing_options.period_start,
            billing_options.period_end,
            billing_options.is_fixed,
        )

    def _mint_token(self) -> str:
        response = self._transport.post(
            OBTAIN_KRAKEN_JWT_MUTATION,
            {"input": {"APIKey": self._api_key}},
            ObtainKrakenTokenResponse,
            description="mint Kraken token",
        )
        return response.data.obtainKrakenToken.token
