"""Unit tests for ``incident_copilot.ops.clock``: SimulatedClock, iso and parse_iso.

Contract: docs/ARCHITECTURE.md section 9. The clock never touches wall time;
``iso`` emits whole-second UTC text and ``parse_iso`` reads it back.
"""
from __future__ import annotations

import unittest

from incident_copilot.ops.clock import DEFAULT_START, SimulatedClock, iso, parse_iso

DEFAULT_START_ISO = "2026-11-03T22:00:00Z"
DEFAULT_START_OFFSET_FORM = "2026-11-03T22:00:00+00:00"


class SimulatedClockTests(unittest.TestCase):
    def test_starts_at_default_start(self) -> None:
        self.assertEqual(SimulatedClock().now(), DEFAULT_START)

    def test_starts_at_the_given_start(self) -> None:
        self.assertEqual(SimulatedClock(start=100.0).now(), 100.0)

    def test_now_is_a_float_even_for_an_int_start(self) -> None:
        self.assertIsInstance(SimulatedClock(start=100).now(), float)

    def test_advance_moves_now_by_exactly_the_given_seconds(self) -> None:
        clock = SimulatedClock()
        clock.advance(2.5)
        self.assertEqual(clock.now(), DEFAULT_START + 2.5)

    def test_advance_accumulates_across_calls(self) -> None:
        clock = SimulatedClock(start=0.0)
        clock.advance(1.0)
        clock.advance(0.5)
        self.assertEqual(clock.now(), 1.5)

    def test_advance_by_zero_is_allowed_and_leaves_now_unchanged(self) -> None:
        clock = SimulatedClock()
        clock.advance(0)
        self.assertEqual(clock.now(), DEFAULT_START)

    def test_advance_by_negative_seconds_raises_value_error(self) -> None:
        with self.assertRaises(ValueError):
            SimulatedClock().advance(-1)

    def test_rejected_negative_advance_leaves_now_unchanged(self) -> None:
        clock = SimulatedClock()
        with self.assertRaises(ValueError):
            clock.advance(-1)
        self.assertEqual(clock.now(), DEFAULT_START)

    def test_two_clocks_do_not_share_state(self) -> None:
        first = SimulatedClock()
        second = SimulatedClock()
        first.advance(10.0)
        self.assertEqual(second.now(), DEFAULT_START)


class IsoTests(unittest.TestCase):
    def test_iso_formats_default_start_as_utc_text(self) -> None:
        self.assertEqual(iso(DEFAULT_START), DEFAULT_START_ISO)

    def test_iso_truncates_fractional_seconds(self) -> None:
        self.assertEqual(iso(DEFAULT_START + 0.999), DEFAULT_START_ISO)

    def test_iso_formats_epoch_zero(self) -> None:
        self.assertEqual(iso(0.0), "1970-01-01T00:00:00Z")

    def test_iso_carries_a_whole_minute(self) -> None:
        self.assertEqual(iso(DEFAULT_START + 60), "2026-11-03T22:01:00Z")

    def test_parse_iso_of_z_form_returns_default_start(self) -> None:
        self.assertEqual(parse_iso(DEFAULT_START_ISO), DEFAULT_START)

    def test_parse_iso_of_offset_form_returns_default_start(self) -> None:
        self.assertEqual(parse_iso(DEFAULT_START_OFFSET_FORM), DEFAULT_START)

    def test_parse_iso_returns_a_float(self) -> None:
        self.assertIsInstance(parse_iso(DEFAULT_START_ISO), float)

    def test_parse_iso_of_garbage_raises_value_error(self) -> None:
        with self.assertRaises(ValueError):
            parse_iso("not a timestamp")

    def test_parse_iso_of_a_bare_date_raises_value_error(self) -> None:
        with self.assertRaises(ValueError):
            parse_iso("2026-11-03")

    def test_parse_iso_of_empty_text_raises_value_error(self) -> None:
        with self.assertRaises(ValueError):
            parse_iso("")

    def test_iso_of_parse_iso_round_trips(self) -> None:
        text = "2026-11-03T21:12:00Z"
        self.assertEqual(iso(parse_iso(text)), text)

    def test_parse_iso_of_iso_round_trips(self) -> None:
        self.assertEqual(parse_iso(iso(DEFAULT_START + 61)), DEFAULT_START + 61)
