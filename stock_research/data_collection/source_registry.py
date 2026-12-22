"""All data sources that agents can use, by their code in the database.

To add one, write a handler class with a SOURCE_CODE and a
handle(symbol, from_date, to_date) method that saves through
stock_research.database.sync_filings, then list it here.
"""

from stock_research.data_collection.providers.nse.business_responsibility_and_sustainability import (
    BusinessResponsibilityDataHandler,
)
from stock_research.data_collection.providers.nse.corporate_governance import (
    CorporateGovernanceDataHandler,
)
from stock_research.data_collection.providers.nse.related_party_transactions import (
    RelatedPartyTransactionsDataHandler,
)
from stock_research.data_collection.providers.nse.shareholding_pattern import (
    ShareholdingPatternDataHandler,
)

SOURCE_HANDLERS = {
    handler.SOURCE_CODE: handler
    for handler in (
        CorporateGovernanceDataHandler,
        ShareholdingPatternDataHandler,
        BusinessResponsibilityDataHandler,
        RelatedPartyTransactionsDataHandler,
    )
}
