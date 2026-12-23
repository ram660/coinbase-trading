import tempfile
import unittest
from pathlib import Path

from cbagent.telegram_feed import AlertStore, _channel_ref, parse_alert


class ParseAlertTest(unittest.TestCase):
    def test_typical_signal(self):
        p = parse_alert("#SOL/USDT LONG\nEntry: 120.5 - 122.5\nTP1: 126\nTP2: 130\nSL: 117\nLeverage 5x")
        self.assertEqual((p["coin"], p["side"]), ("SOL", "BUY"))
        self.assertEqual(p["entry"], 121.5)
        self.assertEqual(p["stop"], 117.0)
        self.assertEqual(p["targets"], [126.0, 130.0])
        self.assertEqual(p["leverage"], 5)

    def test_short_with_tag(self):
        p = parse_alert("Short $DOGE now, entry 0.31, stop loss 0.33, target 0.28")
        self.assertEqual((p["coin"], p["side"], p["entry"], p["stop"], p["targets"]), ("DOGE", "SELL", 0.31, 0.33, [0.28]))

    def test_chatter_is_not_a_trade(self):
        self.assertIsNone(parse_alert("Good morning everyone, big week ahead"))
        self.assertIsNone(parse_alert(""))


class StoreTest(unittest.TestCase):
    def test_dedupe_and_last_id(self):
        with tempfile.TemporaryDirectory() as d:
            store = AlertStore(Path(d))
            msgs = [{"id": 2, "date": "x", "text": "BTC/USDT buy entry 100"}, {"id": 1, "date": "x", "text": "hi"},
                    {"id": 3, "date": "x", "text": ""}]
            self.assertEqual([r["id"] for r in store.add("@c", msgs)], [1, 2])
            self.assertEqual(store.add("@c", msgs), [])
            self.assertEqual(store.last_id("@c"), 2)
            self.assertEqual(store.load()[1]["parsed"]["coin"], "BTC")

    def test_channel_ref(self):
        self.assertEqual(_channel_ref("https://t.me/somechan"), "somechan")
        self.assertEqual(_channel_ref("@somechan"), "somechan")
        self.assertEqual(_channel_ref("-1001234"), -1001234)


if __name__ == "__main__":
    unittest.main()


class BotPullTest(unittest.TestCase):
    def test_bot_pull_filters_chat_and_keeps_offset(self):
        import os
        from cbagent.telegram_feed import bot_pull

        ups = [{"update_id": 10, "channel_post": {"message_id": 5, "date": 0, "chat": {"id": -100, "title": "Alerts"},
                                                   "text": "ETH/USDT LONG entry 3000 SL 2900 TP1 3200"}},
               {"update_id": 11, "message": {"message_id": 1, "date": 0, "chat": {"id": 42}, "text": "hello"}},
               {"update_id": 12, "channel_post": {"message_id": 6, "date": 0, "chat": {"id": -100, "title": "Alerts"},
                                                   "caption": "BTC buy entry 90000"}}]
        calls = []

        def fake(token, offset):
            calls.append(offset)
            return ups if offset == 0 else []

        with tempfile.TemporaryDirectory() as d:
            new, seen = bot_pull(Path(d), {"TELEGRAM_BOT_TOKEN": "t"}, "-100", get_updates=fake)
            self.assertEqual([r["id"] for r in new], [5, 6])
            self.assertEqual(new[0]["parsed"]["stop"], 2900.0)
            self.assertEqual(new[1]["parsed"]["coin"], "BTC")
            self.assertEqual(seen, {"-100": "Alerts", "42": ""})
            bot_pull(Path(d), {"TELEGRAM_BOT_TOKEN": "t"}, "-100", get_updates=fake)
            self.assertEqual(calls, [0, 13])


class TomsFormatTest(unittest.TestCase):
    def test_tracking_line(self):
        p = parse_alert("📡 Tracking on paper: CLOUSDT SHORT @ 0.0415\n50 USDT x4 · targets 0.0405, 0.0397, 0.038 · stop 0.0438")
        self.assertEqual((p["coin"], p["side"], p["entry"], p["stop"], p["leverage"]), ("CLO", "SELL", 0.0415, 0.0438, 4))
        self.assertEqual(p["targets"], [0.0405, 0.0397, 0.038])
