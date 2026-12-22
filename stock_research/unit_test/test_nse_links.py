import unittest
from datetime import date

from stock_research.data_collection.providers.nse.links import (
    NSELinkUtility,
    generate_corporate_governance_link,
    generate_link,
    generate_shareholding_pattern_link,
)


class NSELinkTests(unittest.TestCase):
    def test_generate_link_from_dates(self):
        link = generate_corporate_governance_link(
            "RELIANCE",
            date(2016, 12, 19),
            date(2026, 12, 19),
        )
        self.assertIn("from_date=19-12-2016", link)
        self.assertIn("to_date=19-12-2026", link)
        self.assertIn("issuer=RELIANCE", link)

    def test_generate_link_accepts_iso_strings(self):
        link = generate_corporate_governance_link(
            "reliance",
            "2016-12-19",
            "2026-12-19",
        )
        self.assertIn("issuer=RELIANCE", link)

    def test_class_method(self):
        link = NSELinkUtility.generate_corporate_governance_link(
            "TCS",
            "19-12-2016",
            "19-12-2026",
        )
        self.assertIn("issuer=TCS", link)

    def test_shareholding_pattern_link(self):
        link = generate_shareholding_pattern_link("m&m", "2026-06-19", "2026-12-19")
        self.assertEqual(
            link,
            "https://www.nseindia.in/api/corporate-share-holdings-master"
            "?index=equities&from_date=19-06-2026&to_date=19-12-2026"
            "&symbol=M%26M&csv=true",
        )

    def test_invalid_date_range(self):
        with self.assertRaises(ValueError):
            generate_corporate_governance_link(
                "RELIANCE",
                "2026-12-19",
                "2016-12-19",
            )

    def test_empty_symbol(self):
        with self.assertRaises(ValueError):
            generate_corporate_governance_link(
                "",
                "2016-12-19",
                "2026-12-19",
            )

    def test_generic_template(self):
        template = (
            "https://www.nseindia.com/api/example"
            "?symbol={SYMBOL}&from={from_date}&to={to_date}&section={section}"
        )
        link = generate_link(
            template=template,
            symbol="reliance",
            from_date="2016-12-19",
            to_date="2026-12-19",
            section="integrated-filing",
        )
        self.assertIn("symbol=RELIANCE", link)
        self.assertIn("from=19-12-2016", link)
        self.assertIn("to=19-12-2026", link)

    def test_generic_template_class_method(self):
        link = NSELinkUtility.generate_link(
            "https://example.test/{issuer}?start={from_date}&end={to_date}",
            "RELIANCE",
            date(2026, 1, 1),
            date(2026, 1, 31),
        )
        self.assertIn("/RELIANCE?", link)


if __name__ == "__main__":
    unittest.main()
