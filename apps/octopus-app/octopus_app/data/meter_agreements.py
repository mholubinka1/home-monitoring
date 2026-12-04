from datetime import datetime

from octopus_app.data.octopus.model import Agreement


class MeterAgreements:
    """One meter's tariff agreements, and which of them applies when."""

    def __init__(self, agreements: list[Agreement]) -> None:
        self._agreements = agreements

    def covering(self, instant: datetime) -> Agreement | None:
        # Range containment, not "valid_to is None": Agile contracts renew as
        # fixed one-year terms, so even the active agreement has a valid_to.
        # None is treated as unbounded. Octopus does not produce overlapping
        # agreements for one meter, so the first match in list order is taken.
        return next(
            (
                a
                for a in self._agreements
                if a.valid_from <= instant
                and (a.valid_to is None or instant < a.valid_to)
            ),
            None,
        )

    def for_slot(self, slot: datetime) -> Agreement:
        # In a gap between agreements, or past the end of the last one, the
        # latest agreement that had begun, since a contract is expected to
        # renew; before the first ever began, the first.
        covering = self.covering(slot)
        if covering is not None:
            return covering
        begun = [
            a
            for a in self._agreements
            if a.valid_from <= slot and not a.has_zero_or_negative_width
        ]
        if begun:
            return max(begun, key=lambda a: a.valid_from)
        return min(self._agreements, key=lambda a: a.valid_from)

    def usage_since(self, agreement: Agreement) -> datetime:
        # A contract renewed onto the same product (even after a gap) carries
        # on the same tariff, so its usage history counts, back to the last
        # agreement on a different product.
        earlier_agreements = sorted(
            (
                a
                for a in self._agreements
                if a.valid_from < agreement.valid_from
                and not a.has_zero_or_negative_width
            ),
            key=lambda a: a.valid_from,
            reverse=True,
        )
        since = agreement.valid_from
        for earlier in earlier_agreements:
            if earlier.product_code != agreement.product_code:
                break
            since = earlier.valid_from
        return since
