import logging.config
from datetime import date
from logging import Logger, getLogger
from typing import Any, TypeVar

import requests
from pydantic import BaseModel, Field

from octopus_app.common.config import OctopusAPISettings
from octopus_app.common.decorator import retry
from octopus_app.common.exceptions import APIError
from octopus_app.common.http import raise_for_http_error
from octopus_app.common.logging import APP_LOGGER_NAME, config
from octopus_app.data.octopus.model import BillingPeriod
from octopus_app.data.octopus.transport import OCTOPUS_API_ROOT

logging.config.dictConfig(config)
logger: Logger = getLogger(APP_LOGGER_NAME)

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


class ConsumptionData(BaseModel):
    startDate: date


class TransactionNode(BaseModel):
    # Non-Charge transaction nodes carry none of these fields and are skipped.
    isReversed: bool = False
    consumption: ConsumptionData | None = None


class TransactionEdge(BaseModel):
    node: TransactionNode


class TransactionConnection(BaseModel):
    edges: list[TransactionEdge] = []


class BillNode(BaseModel):
    # Non-statement bill nodes carry no transactions and are skipped.
    transactions: TransactionConnection | None = None


class BillEdge(BaseModel):
    node: BillNode


class BillConnection(BaseModel):
    edges: list[BillEdge] = []


class AccountPayload(BaseModel):
    billingOptions: BillingOptionsData
    bills: BillConnection | None = None

    def latest_charge_start(self) -> date | None:
        """Earliest consumption start among the non-reversed charges on the
        newest statement that has one; None when no statement has any."""
        for bill in self.bills.edges if self.bills else []:
            if bill.node.transactions is None:
                continue
            starts = [
                edge.node.consumption.startDate
                for edge in bill.node.transactions.edges
                if edge.node.consumption is not None and not edge.node.isReversed
            ]
            if starts:
                return min(starts)
        return None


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
    bills(first: 6) {
      edges {
        node {
          ... on StatementType {
            transactions(first: 50) {
              edges {
                node {
                  ... on Charge {
                    isReversed
                    consumption {
                      startDate
                    }
                  }
                }
              }
            }
          }
        }
      }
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

    def get_current_billing_period(self, today: date) -> BillingPeriod:
        token = self._mint_token()
        account = self._transport.post(
            BILLING_OPTIONS_QUERY,
            {"accountNumber": self._account_number},
            BillingOptionsResponse,
            description="fetch billing period",
            token=token,
        ).data.account
        billing_options = account.billingOptions

        anchor = account.latest_charge_start()
        if anchor is not None:
            return BillingPeriod.from_charge_start(anchor, today)
        logger.warning(
            "No usable charge (not reversed, with a consumption start) on the "
            "latest statements to anchor the Billing Period; using the statement "
            "window instead"
        )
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
