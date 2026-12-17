"""Unit tests for Price-Error & Hidden Clearance Sniper."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import sniper  # noqa: E402


def make_default_filter() -> sniper.DealFilter:
    """Create a DealFilter loaded from the repository's config.json."""
    config = sniper.load_config(PROJECT_ROOT / "config.json")
    return sniper.DealFilter.from_config(config)


class TestBrandNewExclusionFilter(unittest.TestCase):
    """Verify strict exclusion of non-new listings while avoiding false positives."""

    def setUp(self) -> None:
        self.deal_filter = make_default_filter()

    def test_excludes_all_required_non_new_terms_case_insensitively(self) -> None:
        excluded_titles = [
            "DeWalt 20V Drill Kit (USED) - 85% off",
            "Apple AirPods Pro - Refurbished Price Error $19",
            "Sony WH-1000XM5 Factory Refurb 80% off",
            "Amazon Renewed Milwaukee Impact Driver $25",
            "Best Buy Open Box LEGO Star Wars Set 75% off",
            "Open-Box 3D Printer Filament Bundle - Free",
            "Pre-Owned Graphics Card Glitch $0.00",
            "Scratch and Dent Tool Chest Hidden Clearance 90% off",
        ]
        for title in excluded_titles:
            with self.subTest(title=title):
                deal = sniper.Deal(
                    deal_id=f"https://example.com/{abs(hash(title))}",
                    title=title,
                    url="https://example.com/deal",
                    source="Test Feed",
                )
                result = self.deal_filter.evaluate(deal)
                self.assertFalse(result.matched, f"Expected '{title}' to be dropped")
                self.assertIsNotNone(result.excluded_by)

    def test_excludes_non_new_condition_found_in_summary(self) -> None:
        deal = sniper.Deal(
            deal_id="https://example.com/1",
            title="DeWalt 20V MAX Brushless Drill $49 (80% off)",
            url="https://example.com/1",
            source="Slickdeals",
            summary="Great deal! Note: Condition: Refurbished by manufacturer.",
        )
        result = self.deal_filter.evaluate(deal)
        self.assertFalse(result.matched)
        self.assertEqual(result.excluded_by.lower(), "refurbished")

    def test_excludes_used_condition_in_summary(self) -> None:
        deal = sniper.Deal(
            deal_id="https://example.com/2",
            title="LEGO Technic Set 75% off",
            url="https://example.com/2",
            source="Reddit r/deals",
            summary="Amazon Warehouse deal - Condition: Used - Very Good.",
        )
        result = self.deal_filter.evaluate(deal)
        self.assertFalse(result.matched)
        self.assertEqual(result.excluded_by.lower(), "used")

    def test_does_not_falsely_exclude_substrings_or_normal_prose(self) -> None:
        valid_deals = [
            sniper.Deal(
                deal_id="https://example.com/a",
                title="Brand New Unused DeWalt Battery Pack 75% off",
                url="https://example.com/a",
                source="Slickdeals",
                summary="Sealed retail box.",
            ),
            sniper.Deal(
                deal_id="https://example.com/b",
                title="Milwaukee M18 Charger - 80% off",
                url="https://example.com/b",
                source="Slickdeals",
                summary="Promo code can be used online or in-store and used with any M18 battery.",
            ),
            sniper.Deal(
                deal_id="https://example.com/c",
                title="Infused Coffee Maker Price Error $5",
                url="https://example.com/c",
                source="Reddit r/deals",
                summary="Focused brewing spout, brand new.",
            ),
        ]
        for deal in valid_deals:
            with self.subTest(title=deal.title):
                result = self.deal_filter.evaluate(deal)
                self.assertTrue(result.matched, f"Expected '{deal.title}' to match")
                self.assertIsNone(result.excluded_by)


class TestDiscountRegexParser(unittest.TestCase):
    """Verify percentage-off regex parsing and false-positive protection."""

    def test_parses_standard_and_range_discounts(self) -> None:
        cases = [
            ("Widget 70% off at Amazon", 70.0),
            ("Huge clearance 75% OFF today", 75.0),
            ("Save 80% on tool set", 80.0),
            ("Save up to 85% with coupon", 85.0),
            ("Clearance rack 50-75% off", 75.0),
            ("Take 72.5% off retail price", 72.5),
            ("90 percent off hidden markdown", 90.0),
            ("Flash sale 70%+ off select items", 70.0),
            ("100% off digital download", 100.0),
        ]
        for text, expected in cases:
            with self.subTest(text=text):
                self.assertEqual(sniper.get_max_discount_percent(text), expected)

    def test_ignores_non_discount_percentages(self) -> None:
        non_discount_texts = [
            "Keychron Q1 75% Mechanical Keyboard $129",
            "80% TKL Wireless Gaming Keyboard",
            "100% Cotton Crewneck T-Shirt $15",
            "Up to 80% faster charging USB-C cable",
            "80% efficiency 850W PSU $89",
            "Bogus typo 150% off",
        ]
        for text in non_discount_texts:
            with self.subTest(text=text):
                self.assertIsNone(sniper.get_max_discount_percent(text))

    def test_threshold_boundary_69_vs_70_percent(self) -> None:
        deal_filter = make_default_filter()

        below = sniper.Deal(
            deal_id="https://example.com/69",
            title="Random Blender 69% off",
            url="https://example.com/69",
            source="Slickdeals",
        )
        at_threshold = sniper.Deal(
            deal_id="https://example.com/70",
            title="Random Blender 70% off",
            url="https://example.com/70",
            source="Slickdeals",
        )

        self.assertFalse(deal_filter.evaluate(below).matched)
        res_70 = deal_filter.evaluate(at_threshold)
        self.assertTrue(res_70.matched)
        self.assertEqual(res_70.priority, "default")
        self.assertIn("Discount: 70% off", res_70.reasons)


class TestTriggerPriorityAndFreeNoise(unittest.TestCase):
    """Verify urgent vs default priorities and free-shipping false-positive filtering."""

    def setUp(self) -> None:
        self.deal_filter = make_default_filter()

    def test_urgent_keywords_assign_urgent_priority(self) -> None:
        urgent_titles = [
            "Home Depot Price Error on Shelving Unit",
            "Target App Glitch $2 Coffee Maker",
            "Amazon Pricing Error 4K Monitor",
            "Walmart Hidden Clearance Patio Set $15",
            "Home Depot Penny Deal LED Bulb",
            "[FREE] Indie Game on Steam",
            "Smart Plug $0.00 after code",
            "100% off Digital Textbook",
            "YMMV Lowe's Tool Cabinet $49",
        ]
        for title in urgent_titles:
            with self.subTest(title=title):
                deal = sniper.Deal(
                    deal_id="https://example.com/u",
                    title=title,
                    url="https://example.com/u",
                    source="Test",
                )
                result = self.deal_filter.evaluate(deal)
                self.assertTrue(result.matched, f"Expected '{title}' to match")
                self.assertEqual(result.priority, "urgent")

    def test_free_shipping_and_hyphenated_free_do_not_trigger(self) -> None:
        noisy_cases = [
            ("Stainless Steel Pan $49.99 + Free Shipping", ""),
            ("BPA-Free Water Bottle $14.99 w/ Free Store Pickup", ""),
            ("Gluten-Free Protein Bars $19 + Free S&H", "Shipping is free w/ Prime."),
            ("Free-Standing Bookshelf $79 + Free Delivery", "Free S/H on orders $35+."),
            (
                "Nike Men's Shoes $32.25 + Free S&H on $50+",
                "Shipping is free on orders $50+ for Nike members (free to join).",
            ),
            (
                "L.L.Bean Outerwear Sale $30",
                "Orders of $99 or more ship free. Shipping adds $8 or is free on $75+. Free 7-day trial.",
            ),
            (
                "Sonic Racing: CrossWorlds Launch Edition (PS5) $20 + Free S&H",
                "Free store pick up or shipping.",
            ),
            (
                "2-Piece Lounge Set $12.99 + Free Shipping w/ Prime or on $35+",
                "Enter coupon code =$12.99.* Free...",
            ),
            (
                "Walgreens Photos - Custom Photo Gift Tags - 10 for $1",
                "Free same day pickup where available or free ship...",
            ),
            (
                "Select Areas: 12-Oz Dark Chocolate Chunks $2.80",
                "Don't have Amazon Prime? Students can get a free 6-Month...",
            ),
            (
                "Miko Massage Gun with Hands Free Strap $44.99",
                "Compact massage gun, free 2 day home delivery.",
            ),
            (
                "No-Price Listing Title",
                "Free store pick up or shipping. Free same day delivery. Free ship...",
            ),
            (
                "Amazon Music Unlimited 3-Month Trial: Free for 3 months",
                "New subscribers pay $0 for 3 months, then $10.99/mo.",
            ),
        ]
        for title, summary in noisy_cases:
            with self.subTest(title=title):
                deal = sniper.Deal(
                    deal_id="https://example.com/n",
                    title=title,
                    url="https://example.com/n",
                    source="Slickdeals",
                    summary=summary,
                )
                result = self.deal_filter.evaluate(deal)
                self.assertFalse(result.matched, f"Unexpected trigger on '{title}': {result.reasons}")

    def test_real_freebies_and_free_bonus_items_still_trigger(self) -> None:
        valid_freebies = [
            ("Bunnyhop - free on Epic Store - ends Dec 31st", ""),
            ("FREE $260 Taco Bell Heated Doormat From Grubhub", ""),
            ("FREE SAMPLE — Shower Steamer Dust Free Shipping", ""),
            ("CRAFTSMAN Air Compressor + FREE Select Accessory $99 + Free Shipping", ""),
            ("Portal 2 on Steam", "Currently free to keep forever on Steam!"),
        ]
        for title, summary in valid_freebies:
            with self.subTest(title=title):
                deal = sniper.Deal(
                    deal_id="https://example.com/f",
                    title=title,
                    url="https://example.com/f",
                    source="Slickdeals",
                    summary=summary,
                )
                result = self.deal_filter.evaluate(deal)
                self.assertTrue(result.matched, f"Expected real freebie '{title}' to match")
                self.assertEqual(result.priority, "urgent")

    def test_watchlist_keywords_match_default_priority(self) -> None:
        deal = sniper.Deal(
            deal_id="https://example.com/w",
            title="Bambu Lab PLA Filament 1kg Spool $12.99",
            url="https://example.com/w",
            source="Reddit r/deals",
        )
        result = self.deal_filter.evaluate(deal)
        self.assertTrue(result.matched)
        self.assertEqual(result.priority, "default")
        self.assertIn("Watchlist: filament", result.reasons)


class TestDeduplicationState(unittest.TestCase):
    """Verify rolling 500-item deduplication and URL canonicalization."""

    def test_rolling_cap_keeps_most_recent_500_ids(self) -> None:
        existing = [f"https://example.com/deal/{i}" for i in range(495)]
        new_ids = [f"https://example.com/deal/{i}" for i in range(495, 510)]

        updated = sniper.update_seen_deals(existing, new_ids, max_items=500)
        self.assertEqual(len(updated), 500)
        self.assertEqual(updated[0], "https://example.com/deal/10")
        self.assertEqual(updated[-1], "https://example.com/deal/509")

    def test_deduplicates_preserving_insertion_order(self) -> None:
        existing = ["id-1", "id-2", "id-3"]
        new_ids = ["id-2", "id-4", "id-4", "id-1", "id-5"]
        updated = sniper.update_seen_deals(existing, new_ids, max_items=500)
        self.assertEqual(updated, ["id-1", "id-2", "id-3", "id-4", "id-5"])

    def test_canonicalize_url_strips_tracking_params_and_fragment(self) -> None:
        u1 = "https://Slickdeals.net/f/12345-deal/?utm_source=rss&utm_medium=feed#comments"
        u2 = "https://slickdeals.net/f/12345-deal"
        self.assertEqual(sniper.canonicalize_url(u1), sniper.canonicalize_url(u2))

    def test_save_and_load_seen_deals_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            state_path = Path(tmpdir) / "seen_deals.json"
            self.assertEqual(sniper.load_seen_deals(state_path), [])

            ids = ["https://example.com/1", "https://example.com/2"]
            sniper.save_seen_deals(state_path, ids)
            self.assertEqual(sniper.load_seen_deals(state_path), ids)


class TestFeedParsingAndDryRun(unittest.TestCase):
    """Verify RSS 2.0/Atom parsing, ntfy formatting, and dry-run isolation."""

    def test_parse_rss_and_reddit_atom_strips_reddit_author_footer(self) -> None:
        rss_xml = """<?xml version="1.0" encoding="UTF-8"?>
        <rss version="2.0">
          <channel>
            <title>Slickdeals</title>
            <item>
              <title>DeWalt 20V Drill - 75% off</title>
              <link>https://slickdeals.net/f/99999?utm_source=rss</link>
              <description>&lt;p&gt;Brand new kit with free shipping.&lt;/p&gt;</description>
            </item>
          </channel>
        </rss>"""

        atom_xml = """<?xml version="1.0" encoding="UTF-8"?>
        <feed xmlns="http://www.w3.org/2005/Atom">
          <title>r/deals</title>
          <entry>
            <id>t3_abc123</id>
            <title>LEGO Set Price Error $5</title>
            <link rel="alternate" href="https://www.reddit.com/r/deals/comments/abc123/lego/" />
            <content type="html">&lt;div&gt;Brand new sealed box!&lt;/div&gt; submitted by /u/used_parts [link] [comments]</content>
          </entry>
        </feed>"""

        rss_deals = sniper.parse_feed(rss_xml, "Slickdeals Frontpage")
        self.assertEqual(len(rss_deals), 1)
        self.assertEqual(rss_deals[0].deal_id, "https://slickdeals.net/f/99999")

        atom_deals = sniper.parse_feed(atom_xml, "Reddit r/deals", is_reddit=True)
        self.assertEqual(len(atom_deals), 1)
        self.assertNotIn("used_parts", atom_deals[0].summary)

        # Verify Reddit author "/u/used_parts" does not falsely exclude the deal.
        deal_filter = make_default_filter()
        result = deal_filter.evaluate(atom_deals[0])
        self.assertTrue(result.matched)
        self.assertEqual(result.priority, "urgent")

    def test_sanitize_header_title_truncates_and_strips_non_latin1(self) -> None:
        raw = "🔥 Price Error — DeWalt “20V” Drill " + ("X" * 200)
        sanitized = sniper.sanitize_header_title(raw, max_length=60)
        self.assertLessEqual(len(sanitized), 60)
        self.assertTrue(sanitized.endswith("..."))
        sanitized.encode("latin-1")  # Must not raise UnicodeEncodeError

    def test_dry_run_does_not_send_or_modify_state_file(self) -> None:
        sample_rss = """<?xml version="1.0" encoding="UTF-8"?>
        <rss version="2.0"><channel><item>
          <title>Price Error: LEGO Millennium Falcon $10</title>
          <link>https://example.com/lego-error</link>
          <description>Brand new in box.</description>
        </item></channel></rss>"""

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            cfg_path = tmp / "config.json"
            state_path = tmp / "seen_deals.json"

            base_cfg = sniper.load_config(PROJECT_ROOT / "config.json")
            base_cfg["feeds"] = [{"name": "Mock Feed", "url": "https://example.com/rss", "enabled": True}]
            cfg_path.write_text(json.dumps(base_cfg), encoding="utf-8")
            state_path.write_text("[]\n", encoding="utf-8")

            with (
                patch("sniper.fetch_feed_xml", return_value=sample_rss),
                patch("sniper.send_ntfy_alert") as mock_send,
            ):
                exit_code = sniper.run_sniper(cfg_path, state_path, dry_run=True)

            self.assertEqual(exit_code, 0)
            mock_send.assert_not_called()
            self.assertEqual(sniper.load_seen_deals(state_path), [])

    def test_live_run_sends_once_and_deduplicates_second_run(self) -> None:
        sample_rss = """<?xml version="1.0" encoding="UTF-8"?>
        <rss version="2.0"><channel><item>
          <title>Glitch: 3D Printer $19</title>
          <link>https://example.com/printer-glitch</link>
          <description>Brand new.</description>
        </item></channel></rss>"""

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            cfg_path = tmp / "config.json"
            state_path = tmp / "seen_deals.json"

            base_cfg = sniper.load_config(PROJECT_ROOT / "config.json")
            base_cfg["feeds"] = [{"name": "Mock Feed", "url": "https://example.com/rss", "enabled": True}]
            cfg_path.write_text(json.dumps(base_cfg), encoding="utf-8")
            state_path.write_text("[]\n", encoding="utf-8")

            mock_resp = MagicMock()
            mock_resp.status = 200
            mock_resp.__enter__.return_value = mock_resp
            mock_resp.__exit__.return_value = None

            with (
                patch("sniper.fetch_feed_xml", return_value=sample_rss),
                patch("urllib.request.urlopen", return_value=mock_resp) as mock_urlopen,
            ):
                code1 = sniper.run_sniper(cfg_path, state_path, dry_run=False, ntfy_topic="secret-test-topic")
                code2 = sniper.run_sniper(cfg_path, state_path, dry_run=False, ntfy_topic="secret-test-topic")

            self.assertEqual(code1, 0)
            self.assertEqual(code2, 0)
            self.assertEqual(mock_urlopen.call_count, 1)

            sent_req = mock_urlopen.call_args[0][0]
            self.assertEqual(sent_req.full_url, "https://ntfy.sh/secret-test-topic")
            self.assertEqual(sent_req.get_header("Priority"), "urgent")
            self.assertEqual(sent_req.get_header("Click"), "https://example.com/printer-glitch")
            self.assertEqual(
                sniper.load_seen_deals(state_path),
                ["https://example.com/printer-glitch"],
            )


if __name__ == "__main__":
    unittest.main()
