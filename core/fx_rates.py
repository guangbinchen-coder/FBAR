"""
fx_rates.py
汇率服务 — FinCEN 官方年末汇率 + 实时 API 备用

FBAR 规则：使用申报税年的 12月31日 汇率（FinCEN 官方发布）
来源: https://bsaefiling.fincen.treas.gov/ratesList.html
维护: 每年1月更新上一年度汇率
"""

import os
from datetime import datetime
from typing import Optional

import httpx  # pip install httpx


# ── FinCEN 官方历史汇率（USD为1单位的外币数量，即外币/USD）──

FINCEN_OFFICIAL_RATES: dict[int, dict[str, float]] = {
    # 税年: {货币代码: 外币对1USD的汇率}
    2024: {
        "CNY": 7.1786,   # 人民币
        "HKD": 7.7738,   # 港币
        "TWD": 32.548,   # 新台币
        "SGD": 1.3444,   # 新加坡元
        "JPY": 157.13,   # 日元
        "EUR": 0.9628,   # 欧元
        "GBP": 0.7963,   # 英镑
        "CAD": 1.4389,   # 加元
        "AUD": 1.5985,   # 澳元
        "KRW": 1470.9,   # 韩元
        "INR": 85.614,   # 印度卢比
    },
    2023: {
        "CNY": 7.0999,
        "HKD": 7.8106,
        "TWD": 31.157,
        "SGD": 1.3228,
        "JPY": 141.90,
        "EUR": 0.9043,
        "GBP": 0.7852,
        "CAD": 1.3254,
    },
    2022: {
        "CNY": 6.9003,
        "HKD": 7.7999,
        "TWD": 30.649,
        "SGD": 1.3390,
        "JPY": 131.94,
        "EUR": 0.9344,
        "GBP": 0.8309,
    },
}

# exchangerate-api.com 免费档：1500次/月，足够MVP使用
EXCHANGE_RATE_API_URL = "https://v6.exchangerate-api.com/v6/{api_key}/pair/USD/{currency}"


class FXRateService:
    """汇率查询服务"""

    def __init__(self, api_key: Optional[str] = None):
        self.api_key = api_key or os.environ.get("EXCHANGE_RATE_API_KEY", "")

    def get_fincen_rate(self, currency: str, tax_year: int) -> Optional[float]:
        """获取 FinCEN 官方年末汇率（最权威，FBAR 首选）"""
        year_rates = FINCEN_OFFICIAL_RATES.get(tax_year, {})
        return year_rates.get(currency.upper())

    def get_live_rate(self, currency: str) -> Optional[float]:
        """获取实时汇率（备用，用于当年估算）"""
        if not self.api_key:
            return None
        try:
            url = EXCHANGE_RATE_API_URL.format(
                api_key=self.api_key, currency=currency.upper()
            )
            resp = httpx.get(url, timeout=5.0)
            data = resp.json()
            if data.get("result") == "success":
                return data.get("conversion_rate")
        except Exception:
            pass
        return None

    def get_rate(self, currency: str, tax_year: int) -> tuple[float, str]:
        """
        获取汇率，优先级：FinCEN官方 > 实时API > 硬编码默认值
        返回: (汇率, 来源说明)
        """
        # 1. FinCEN 官方（最高优先级，FBAR 合规要求）
        fincen_rate = self.get_fincen_rate(currency, tax_year)
        if fincen_rate:
            return fincen_rate, f"FinCEN {tax_year}年末官方汇率"

        # 2. 实时 API（当年估算，年末需替换为官方汇率）
        if tax_year == datetime.now().year:
            live_rate = self.get_live_rate(currency)
            if live_rate:
                return live_rate, "实时汇率（仅供估算，申报时请使用FinCEN官方汇率）"

        # 3. 硬编码默认值（兜底，附警告）
        defaults = {"CNY": 7.2, "HKD": 7.8, "TWD": 31.0}
        default = defaults.get(currency.upper(), 1.0)
        return default, f"估算汇率（{currency}官方汇率未找到，请手动核对）"

    def convert_to_usd(
        self, amount: float, currency: str = "CNY", tax_year: int = 2024
    ) -> float:
        """
        将外币金额换算为 USD
        FBAR 逻辑: USD = 外币金额 / 汇率（外币/USD）
        """
        rate, _ = self.get_rate(currency, tax_year)
        if rate == 0:
            return 0.0
        return round(amount / rate, 2)

    def convert_batch(
        self,
        amounts: list[tuple[float, str]],  # [(金额, 货币代码), ...]
        tax_year: int = 2024,
    ) -> list[dict]:
        """批量换算，返回详细结果"""
        results = []
        for amount, currency in amounts:
            rate, source = self.get_rate(currency, tax_year)
            usd = round(amount / rate, 2) if rate else 0.0
            results.append({
                "original_amount": amount,
                "currency":        currency,
                "usd_amount":      usd,
                "rate_used":       rate,
                "rate_source":     source,
            })
        return results

    def format_rate_table(self, tax_year: int = 2024) -> str:
        """生成给用户展示的汇率参考表"""
        rates = FINCEN_OFFICIAL_RATES.get(tax_year, {})
        lines = [f"FinCEN {tax_year} 年末官方汇率（外币/USD）\n"]
        currency_names = {
            "CNY": "人民币", "HKD": "港币", "TWD": "新台币",
            "SGD": "新加坡元", "JPY": "日元", "EUR": "欧元", "GBP": "英镑",
        }
        for code, rate in rates.items():
            name = currency_names.get(code, code)
            lines.append(f"  {code} ({name}): {rate}")
        return "\n".join(lines)


if __name__ == "__main__":
    fx = FXRateService()

    # 测试换算
    test_cases = [
        (52_400, "CNY"),
        (80_000, "HKD"),
        (500_000, "TWD"),
    ]
    print("汇率换算测试 (税年2024):\n")
    for amount, currency in test_cases:
        usd = fx.convert_to_usd(amount, currency, 2024)
        rate, source = fx.get_rate(currency, 2024)
        print(f"  {currency} {amount:,.0f} → USD ${usd:,.2f}  ({source})")

    print("\n" + fx.format_rate_table(2024))
