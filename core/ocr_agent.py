"""
ocr_agent.py
Claude Vision OCR — 中国银行对账单智能提取

用 Claude 的多模态能力替代 PaddleOCR，优势：
- 无需本地安装大型模型
- 中文银行账单识别更准（理解上下文语义）
- 直接输出结构化 JSON，省去 NER 后处理步骤
- 同时支持 PDF、截图、扫描件
"""

import base64
import json
import re
from pathlib import Path
from typing import Optional
import anthropic

from core.fbar_rules import AccountType, ForeignAccount, FBARRulesEngine
from core.fx_rates import FXRateService


SYSTEM_PROMPT = """你是专业的金融文档分析助手，专门处理中国银行、证券、支付平台的对账单。

你的任务是从用户提供的图片或PDF截图中，精准提取所有金融账户信息，用于美国 FBAR 申报。

提取规则（严格遵守）：
1. 账户余额：提取"年内最高单日余额"，非年末余额。若文档只显示某月余额，注明数据来源。
2. 账户号码：仅保留后4位用于展示，在 last4 字段填写。若能看到完整账号，在 full_account_no 填写（将被加密存储）。
3. 机构名称：同时提供中文原名和英文标准名。
4. 账户类型分类：
   - bank: 活期、定期、大额存单、储蓄卡账户
   - securities: 股票账户、沪深港通账户
   - mutual_fund: 基金账户、余额宝、理财产品
   - insurance: 含现金价值的寿险（需注明是否有CSV）
   - digital_wallet: 支付宝余额（非余额宝部分）、微信零钱
5. 置信度：对每个字段给出 0-1 的置信度。余额数字识别不清时置信度<0.7，建议人工核对。
6. 缺失字段：在 missing_fields 列出必填但未能从文档获取的字段。

严格返回以下 JSON 格式，不要添加任何说明文字：
{
  "accounts": [
    {
      "institution_cn": "招商银行",
      "institution_en": "China Merchants Bank",
      "account_type": "bank",
      "last4": "6821",
      "full_account_no": null,
      "max_balance_cny": 52400.00,
      "currency": "CNY",
      "balance_date_note": "2024年内最高余额（来源：年度账单）",
      "branch_address_cn": "上海市浦东新区世纪大道100号",
      "branch_address_en": null,
      "confidence": 0.92,
      "notes": ""
    }
  ],
  "document_type": "bank_statement",
  "document_period": "2024-01 ~ 2024-12",
  "scan_confidence": 0.90,
  "missing_fields": ["branch_address_en"],
  "warnings": ["余额宝账户同时需考虑PFIC申报"]
}"""


class OCRAgent:
    """Claude Vision 文档提取 Agent"""

    def __init__(self, api_key: Optional[str] = None):
        import os
        self.client = anthropic.Anthropic(
            api_key=api_key or os.environ.get("ANTHROPIC_API_KEY")
        )
        self.rules_engine = FBARRulesEngine()
        self.fx_service   = FXRateService()
        self.model        = "claude-sonnet-4-6"

    # ── 文件加载 ──────────────────────────────────────────

    def load_image(self, file_path: str) -> tuple[str, str]:
        """加载图片文件，返回 (base64_data, media_type)"""
        path = Path(file_path)
        suffix = path.suffix.lower()
        media_type_map = {
            ".jpg":  "image/jpeg",
            ".jpeg": "image/jpeg",
            ".png":  "image/png",
            ".gif":  "image/gif",
            ".webp": "image/webp",
        }
        media_type = media_type_map.get(suffix, "image/jpeg")
        with open(file_path, "rb") as f:
            data = base64.standard_b64encode(f.read()).decode("utf-8")
        return data, media_type

    def load_pdf_as_images(self, file_path: str) -> list[tuple[str, str]]:
        """
        PDF 转图片后逐页处理
        依赖: pip install pdf2image
        需要系统安装 poppler（macOS: brew install poppler）
        """
        try:
            from pdf2image import convert_from_path
            import io
            pages = convert_from_path(file_path, dpi=200)
            results = []
            for page in pages:
                buf = io.BytesIO()
                page.save(buf, format="PNG")
                data = base64.standard_b64encode(buf.getvalue()).decode("utf-8")
                results.append((data, "image/png"))
            return results
        except ImportError:
            raise RuntimeError(
                "pdf2image 未安装。请运行: pip install pdf2image\n"
                "同时需要安装 poppler: brew install poppler (macOS) 或 apt install poppler-utils (Linux)"
            )

    # ── OCR 核心 ──────────────────────────────────────────

    def extract_from_image(self, image_data: str, media_type: str) -> dict:
        """单张图片 → 结构化账户数据"""
        response = self.client.messages.create(
            model=self.model,
            max_tokens=2000,
            system=SYSTEM_PROMPT,
            messages=[
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "image",
                            "source": {
                                "type":       "base64",
                                "media_type": media_type,
                                "data":       image_data,
                            },
                        },
                        {
                            "type": "text",
                            "text": "请分析这份银行/金融机构文档，提取所有账户信息用于FBAR申报。",
                        },
                    ],
                }
            ],
        )

        raw = response.content[0].text.strip()

        # 清理 markdown 代码块标记
        raw = re.sub(r"^```(?:json)?\s*", "", raw)
        raw = re.sub(r"\s*```$", "", raw)

        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            # 容错：尝试提取JSON片段
            match = re.search(r'\{.*\}', raw, re.DOTALL)
            if match:
                return json.loads(match.group())
            raise ValueError(f"Claude 返回内容无法解析为 JSON:\n{raw[:300]}")

    def extract_from_file(self, file_path: str) -> dict:
        """处理任意文件（图片或PDF），合并多页结果"""
        path = Path(file_path)

        if path.suffix.lower() == ".pdf":
            pages = self.load_pdf_as_images(file_path)
            all_accounts = []
            for page_data, media_type in pages:
                result = self.extract_from_image(page_data, media_type)
                all_accounts.extend(result.get("accounts", []))
            # 合并结果（以第一页为基础，追加后续页的账户）
            merged = result  # 最后一页的元数据
            merged["accounts"] = all_accounts
            return merged
        else:
            img_data, media_type = self.load_image(file_path)
            return self.extract_from_image(img_data, media_type)

    # ── 后处理：转换为 ForeignAccount 对象 ───────────────

    def to_foreign_accounts(
        self, ocr_result: dict, tax_year: int = 2024
    ) -> list[ForeignAccount]:
        """将 OCR JSON 结果转换为 ForeignAccount 数据模型"""
        accounts = []
        fx = self.fx_service

        for item in ocr_result.get("accounts", []):
            # 账户类型映射
            type_map = {
                "bank":           AccountType.BANK,
                "securities":     AccountType.SECURITIES,
                "mutual_fund":    AccountType.MUTUAL_FUND,
                "insurance":      AccountType.INSURANCE,
                "digital_wallet": AccountType.DIGITAL_WALLET,
            }
            acct_type = type_map.get(item.get("account_type", "bank"), AccountType.BANK)

            # 余额换算
            cny = float(item.get("max_balance_cny", 0))
            currency = item.get("currency", "CNY")
            usd = fx.convert_to_usd(cny, currency, tax_year)

            # 机构英文名标准化
            institution_en = item.get("institution_en") or \
                self.rules_engine.normalize_bank_name(item.get("institution_cn", ""))

            accounts.append(ForeignAccount(
                institution_cn=item.get("institution_cn", ""),
                institution_en=institution_en,
                account_type=acct_type,
                max_balance_cny=cny,
                max_balance_usd=usd,
                currency=currency,
                country=item.get("country", "CN"),
                last4=item.get("last4", ""),
                full_account_no=item.get("full_account_no"),
                branch_address=item.get("branch_address_en") or item.get("branch_address_cn"),
                notes=item.get("notes", ""),
            ))

        return accounts

    def scan_and_evaluate(
        self, file_path: str, tax_year: int = 2024
    ) -> tuple[list[ForeignAccount], dict]:
        """
        完整扫描流程：文件 → OCR → 账户对象 → 原始OCR结果
        返回: (accounts_list, raw_ocr_result)
        """
        raw = self.extract_from_file(file_path)
        accounts = self.to_foreign_accounts(raw, tax_year)
        return accounts, raw


# ── 简单测试（不需要真实文件）───────────────────────────

if __name__ == "__main__":
    # 模拟 OCR 结果（用于单元测试，不需要调用 API）
    mock_ocr = {
        "accounts": [
            {
                "institution_cn": "招商银行",
                "institution_en": "China Merchants Bank",
                "account_type": "bank",
                "last4": "6821",
                "max_balance_cny": 52400.0,
                "currency": "CNY",
                "confidence": 0.95,
            },
            {
                "institution_cn": "余额宝",
                "institution_en": "Yu'e Bao (Ant Group)",
                "account_type": "mutual_fund",
                "last4": "",
                "max_balance_cny": 12600.0,
                "currency": "CNY",
                "confidence": 0.88,
            },
        ],
        "scan_confidence": 0.92,
        "missing_fields": ["branch_address_en"],
    }

    from core.fx_rates import FXRateService
    fx = FXRateService()

    print("OCR 模拟结果:")
    for acct in mock_ocr["accounts"]:
        cny = acct["max_balance_cny"]
        usd = fx.convert_to_usd(cny, "CNY", 2024)
        print(f"  {acct['institution_cn']}: ¥{cny:,.0f} → ${usd:,.2f}")
