"""Weather provider contract. Never use a real device, location or network."""
from datetime import datetime
import unittest
from unittest.mock import Mock, patch
from urllib.parse import urlsplit, parse_qs

from heybox import harness, settings, weather


class ForecastTests(unittest.TestCase):
    def setUp(self):
        self.now = self.enterContext(patch.object(weather, "datetime"))
        self.now.now.return_value = datetime(2026, 12, 30, 22, tzinfo=weather._ZONE)
        self.clock = self.enterContext(patch.object(weather, "monotonic", return_value=0))
        self.forecast = weather.Weather("广州", "eth0")
        self.data = {
            "utc_offset_seconds": 28800,
            "current": {"time": "2026-12-30T22:00", "weather_code": 1, "temperature_2m": -3.1},
            "daily": {"time": ["2026-12-30", "2026-12-31", "2027-01-01"],
                      "weather_code": [0, 61, 71], "temperature_2m_min": [-5, 3, -8],
                      "temperature_2m_max": [3, 10, 0], "precipitation_probability_max": [0, 80, None]},
        }

    def test_complete_weather_requests_only(self):
        for phrase, city, day in [
            ("查询一下今天天气怎么样", "", "今天"), ("今天天天天气怎么样", "", "今天"),
            ("现在的气温多少度", "", "现在"), ("深圳气温是多少", "深圳", "现在"),
            ("请问广州后天要带伞吗", "广州", "后天"), ("明天上海会下雨吗", "上海", "明天"),
            ("北京市明日天气如何", "北京", "明天"), ("这里天气预报", "", "今天"),
        ]:
            self.assertEqual(weather.parse(phrase), (city, day), phrase)
        for phrase in ("不要查天气", "播放天气预报", "问助手今天天气", "明天后天的天气", "未知地区天气",
                       "今天天气怎么样然后停止播放", "天气预报是怎么做出来的"):
            self.assertIsNone(weather.parse(phrase), phrase)

    def test_default_off_does_not_make_requests(self):
        models = Mock()
        with patch.object(weather, "_request") as fetch:
            box = harness.SpeakerHarness(settings.DEFAULTS, models, Mock(), Mock())
            self.assertIn("设置城市", box.handle("明天北京会下雨吗"))
            fetch.assert_not_called()
            models.reply.assert_not_called()

    def test_voice_routing_and_cache_by_city(self):
        with patch.object(weather, "_request", return_value=self.data) as fetch:
            cfg = dict(settings.DEFAULTS, network="eth0", weather_city="广州")
            box = harness.SpeakerHarness(cfg, Mock(), Mock(), Mock())
            self.assertIn("广州明天小雨，气温3度到10度，最高降水概率百分之80", box.handle("明天会下雨吗"))
            self.assertIn("零下3度", box.handle("现在气温是多少"))
            fetch.assert_called_once_with("广州", "eth0")
            self.assertEqual(box.handle("北京后天天气"), "北京后天小雪，气温零下8度到0度。")
            fetch.assert_called_with("北京", "eth0")
            box.models.reply.assert_not_called()

    def test_expiry_and_offline_fallback(self):
        with patch.object(weather, "_request", return_value=self.data) as fetch:
            report = self.forecast.report
            initial = report("", "明天")
            fetch.side_effect = OSError("private")
            self.clock.return_value = 899
            self.assertEqual(report("", "明天"), initial)
            self.clock.return_value = 900
            self.assertIn("上次预报", report("", "明天"))
            self.assertIn("暂时查不到", report("", "现在"))
            self.clock.return_value = 7200
            self.assertIn("暂时查不到", report("", "后天"))
            self.now.now.return_value = datetime(2026, 12, 31, 0, 1, tzinfo=weather._ZONE)
            self.clock.return_value = 1200
            self.assertIn("暂时查不到", report("", "今天"))

    def test_reject_invalid_data(self):
        for key, value in [("temperature_2m_max", [100, 100, 100]), ("weather_code", [True]),
                           ("weather_code", [999]), ("weather_code", []), ("time", ["wrong day"]),
                           ("precipitation_probability_max", ["private"]), ("temperature_2m_min", [float("nan")])]:
            with self.subTest(key=key), patch.dict(self.data["daily"], {key: value}), \
                    patch.object(weather, "_request", return_value=self.data):
                self.assertEqual(self.forecast.report("", "今天"), "暂时查不到天气，请稍后再试。")
                self.assertFalse(self.forecast.cache)

    def test_fixed_https_host_no_free_text_no_redirects_and_bounded_response(self):
        with patch.object(weather.http.client, "HTTPSConnection") as https, \
                patch.object(weather.network, "source", return_value=("192.0.2.1", 0)) as source:
            client = https.return_value
            response = client.getresponse.return_value.__enter__.return_value
            response.status, response.length = 200, 0
            response.read.return_value = b"{}"
            self.assertEqual(weather._request("广州", "eth0"), {})
            source.assert_called_once_with("eth0", "api.open-meteo.com")
            https.assert_called_once_with("api.open-meteo.com", timeout=5, source_address=("192.0.2.1", 0))
            method, path = client.request.call_args.args
            self.assertEqual(method, "GET")
            parsed = urlsplit(path)
            self.assertEqual(parsed.path, "/v1/forecast")
            params = parse_qs(parsed.query)
            self.assertEqual(set(params), {"latitude", "longitude", "forecast_days", "timezone", "current", "daily"})
            self.assertEqual((params["latitude"][0], params["longitude"][0]), weather.CITIES["广州"])
            response.read.return_value = b" " * 65536 + b"0"
            with self.assertRaises(ValueError):
                weather._request("北京", "")
            response.status = 302
            with self.assertRaises(ValueError):
                weather._request("北京", "")
            self.assertEqual(https.call_count, 3)
