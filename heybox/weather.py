"""Opt-in Chinese forecasts. Only local city coordinates leave the speaker."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import http.client
import json
from pathlib import Path
import re
from time import monotonic
from urllib.parse import urlencode

from . import network

_HOST = "api.open-meteo.com"
_ZONE = timezone(timedelta(hours=8))
_DAYS = ("今天", "明天", "后天")
_CODES = {
    0: "晴", 1: "大致晴朗", 2: "多云", 3: "阴", 45: "有雾", 48: "有冻雾",
    51: "毛毛雨", 53: "毛毛雨", 55: "毛毛雨", 56: "冻雨", 57: "冻雨",
    61: "小雨", 63: "中雨", 65: "大雨", 66: "冻雨", 67: "冻雨",
    71: "小雪", 73: "中雪", 75: "大雪", 77: "有雪粒", 80: "阵雨",
    81: "阵雨", 82: "强阵雨", 85: "阵雪", 86: "强阵雪", 95: "雷雨",
    96: "雷雨伴冰雹", 99: "雷雨伴冰雹",
}
CITIES = {}
for line in Path(__file__).with_name("cities.txt").read_text(encoding="utf-8").splitlines():
    if line and not line.startswith("#"):
        city, latitude, longitude = line.split()
        CITIES[city] = (latitude, longitude)

_DAY = r"(今天|明天|后天|现在|今日|明日|当前)"
_REQUEST = re.compile(
    r"(?:请问|请)?(?:帮我|给我)?(?:查(?:询)?(?:一下|下)?|播报(?:一下)?|告诉我)?"
    rf"{_DAY}?(本地|这里|[一-龥]{{2,9}}?)?{_DAY}?的?"
    r"(天气(?:预报|怎么样|怎样|如何|好不好|情况)?|(?:气温|温度)(?:是?多少度?|多高)?|"
    r"(?:会不会|会|要|有)?下雨吗?|有没有雨|有雨吗|要带伞吗|需要带伞吗|降水概率(?:是多少)?)"
    r"[呢啊呀吧]?")


def parse(text):
    """Return a local dictionary key, never send a free-text query to a provider."""
    if len(text) > 40:
        return
    # The streaming recognizer can repeat 天 at the boundary of 今天 + 天气.
    text = re.sub(r"([今明后])天{3,5}气", r"\1天天气", text)
    text = re.sub(r"^天{2,5}气", "天气", text)
    match = _REQUEST.fullmatch(text.replace("，", "").replace(",", ""))
    if not match:
        return
    before, place, after, question = match.groups()
    if before and after:
        return
    # If the optional city matched a standalone day, prefer the day.
    if place in (*_DAYS, "现在", "当前", "今日", "明日") and not (before or after):
        before, place = place, None
    if place in ("这里", "本地", None):
        place = ""
    else:
        place = place.removesuffix("市")
        if place not in CITIES:
            return
    day = before or after or "今天"
    day = {"今日": "今天", "明日": "明天", "当前": "现在"}.get(day, day)
    if not before and not after and question.startswith(("气温", "温度")):
        day = "现在"
    return place, day


def _request(city, interface):
    lat, lon = CITIES[city]
    params = urlencode(dict(latitude=lat, longitude=lon, timezone="Asia/Shanghai",
                            forecast_days=3, current="temperature_2m,weather_code",
                            daily="weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max"))
    with closing(http.client.HTTPSConnection(_HOST, timeout=5,
                                            source_address=network.source(interface, _HOST))) as client:
        client.request("GET", "/v1/forecast?" + params)
        with client.getresponse() as response:
            if response.status != 200:
                raise ValueError
            data = response.read(65537)
            if len(data) > 65536 or response.length:
                raise ValueError
    return json.loads(data)


def _value(value, low=-95, high=65):
    if type(value) not in (float, int) or not low <= value <= high:
        raise ValueError
    return round(value)


def _degrees(value):
    return ("零下" if value < 0 else "") + str(abs(value)) + "度"


def _condition(code):
    if type(code) is not int or code not in _CODES:
        raise ValueError
    return _CODES[code]


def _forecast(data, today):
    current, daily = data["current"], data["daily"]
    if data["utc_offset_seconds"] != 28800 or current["time"][:10] != today.isoformat():
        raise ValueError
    lines = {"现在": _condition(current["weather_code"]) + "，气温" + _degrees(_value(current["temperature_2m"]))}
    for i, day in enumerate(_DAYS):
        if daily["time"][i] != (today + timedelta(days=i)).isoformat():
            raise ValueError
        condition = _condition(daily["weather_code"][i])
        low = _value(daily["temperature_2m_min"][i])
        high = _value(daily["temperature_2m_max"][i])
        if low > high:
            raise ValueError
        line = f"{condition}，气温{_degrees(low)}到{_degrees(high)}"
        prob = daily["precipitation_probability_max"][i]
        if prob is not None:
            line += f"，最高降水概率百分之{_value(prob, 0, 100)}"
        lines[day] = line
    return lines


class Weather:
    def __init__(self, default_city, interface):
        self.default_city = default_city
        self.interface = interface
        self.cache = {}

    def report(self, city, day):
        if not self.default_city:
            return "请先在天气预报中设置城市，或说“帮助”。"
        city = city or self.default_city
        today = datetime.now(_ZONE).date()
        now = monotonic()
        cached = self.cache.get(city)
        if not cached or cached[0] != today or now - cached[1] >= 900:
            try:
                lines = _forecast(_request(city, self.interface), today)
            except (OSError, http.client.HTTPException, KeyError, IndexError, TypeError, ValueError, RecursionError):
                if cached and cached[0] == today and now - cached[1] < 7200 and day != "现在":
                    return "暂时无法更新。上次预报，" + city + day + cached[2][day] + "。"
                return "暂时查不到天气，请稍后再试。"
            self.cache[city] = today, now, lines
        return city + day + self.cache[city][2][day] + "。"
