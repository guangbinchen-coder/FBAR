"""
fbar_rules.py
FBAR 核心判断规则引擎

规则来源: 31 CFR 1010.350, FinCEN Form 114 Instructions (2024)
维护: 每年4月前核对 FinCEN 最新说明更新阈值和规则
"""

from dataclasses import dataclass, field
from enum import Enum
from typing import Optional


# ── 枚举类型 ──────────────────────────────────────────────

class ResidentStatus(str, Enum):
    CITIZEN        = "citizen"        # 美国公民
    GREEN_CARD     = "green_card"     # 绿卡持有者
    SPT_MET        = "spt_met"        # H-1B/L-1 通过实质居留测试
    EXEMPT_ALIEN   = "exempt_alien"   # F-1/J-1 豁免个人（前5年）
    NON_RESIDENT   = "non_resident"   # 非居民，不满足任何条件

class AccountType(str, Enum):
    BANK           = "bank"           # 银行存款（活期/定期/大额存单）
    SECURITIES     = "securities"     # 证券/股票账户
    MUTUAL_FUND    = "mutual_fund"    # 公募基金（含余额宝/货币基金）
    INSURANCE      = "insurance"      # 有现金价值的寿险
    DIGITAL_WALLET = "digital_wallet" # 支付宝余额/微信零钱（保守处理）
    OTHER          = "other"          # 其他金融账户

class HoldingType(str, Enum):
    SOLE           = "sole"           # 本人单独持有
    JOINT          = "joint"          # 与他人（含配偶）共同持有
    SIGNATORY      = "signatory"      # 有签字权但非所有人

class FilingVerdict(str, Enum):
    REQUIRED       = "required"       # 需要申报
    NOT_REQUIRED   = "not_required"   # 无需申报
    BORDERLINE     = "borderline"     # 接近门槛，需进一步确认
    EXEMPT         = "exempt"         # 身份豁免


# ── 数据结构 ──────────────────────────────────────────────

@dataclass
class ForeignAccount:
    """单个海外金融账户"""
    institution_cn:   str                  # 开户机构中文名
    institution_en:   str                  # 开户机构英文名（用于FinCEN 114）
    account_type:     AccountType
    holding_type:     HoldingType          = HoldingType.SOLE
    max_balance_cny:  float                = 0.0   # 年内最高余额（人民币）
    max_balance_usd:  float                = 0.0   # 换算后美元
    currency:         str                  = "CNY"
    country:          str                  = "CN"
    last4:            str                  = ""    # 账号尾4位
    full_account_no:  Optional[str]        = None  # 完整账号（用于申报）
    branch_address:   Optional[str]        = None  # 支行地址（英文，必填项）
    notes:            str                  = ""

@dataclass
class FBARScanInput:
    """用户输入的完整信息"""
    tax_year:         int              = 2024
    resident_status:  ResidentStatus   = ResidentStatus.GREEN_CARD
    accounts:         list[ForeignAccount] = field(default_factory=list)
    has_prior_missed: bool             = False   # 历史是否有漏报
    spouse_is_usper:  bool             = False   # 配偶是否也是美国税务居民

@dataclass
class FBARVerdict:
    """判断结果"""
    verdict:          FilingVerdict
    total_usd:        float
    threshold:        float            = 10_000.0
    excess_usd:       float            = 0.0
    filing_deadline:  str              = "2025-10-15"   # 自动延期后截止日
    accounts_to_file: list[ForeignAccount] = field(default_factory=list)
    warnings:         list[str]        = field(default_factory=list)
    actions:          list[str]        = field(default_factory=list)
    prior_year_risk:  bool             = False


# ── 核心规则引擎 ──────────────────────────────────────────

class FBARRulesEngine:
    """
    FBAR 申报义务判断引擎
    
    判断顺序（严格按FinCEN规则）：
    1. 身份检查 → 豁免身份直接返回
    2. 账户类型过滤 → 非金融账户排除
    3. 余额聚合 → 所有账户年内峰值合计
    4. 阈值判断 → >$10,000 触发申报义务
    5. 补充检查 → 配偶、签字权、历史漏报
    """

    FILING_THRESHOLD = 10_000.0  # USD

    # 豁免身份 — 这些状态无FBAR申报义务
    EXEMPT_STATUSES = {
        ResidentStatus.EXEMPT_ALIEN,
        ResidentStatus.NON_RESIDENT,
    }

    # 各银行标准英文名映射（OCR识别后标准化用）
    BANK_NAME_MAP = {
        "招商银行":   "China Merchants Bank",
        "工商银行":   "Industrial and Commercial Bank of China (ICBC)",
        "建设银行":   "China Construction Bank (CCB)",
        "中国银行":   "Bank of China",
        "农业银行":   "Agricultural Bank of China (ABC)",
        "交通银行":   "Bank of Communications",
        "浦发银行":   "Shanghai Pudong Development Bank (SPD Bank)",
        "中信银行":   "China CITIC Bank",
        "光大银行":   "China Everbright Bank",
        "华夏银行":   "Hua Xia Bank",
        "民生银行":   "China Minsheng Bank",
        "平安银行":   "Ping An Bank",
        "邮储银行":   "Postal Savings Bank of China (PSBC)",
        "兴业银行":   "Industrial Bank Co. Ltd.",
        "支付宝":     "Alipay (Ant Group Co., Ltd.)",
        "微信":       "WeChat Pay (Tencent Holdings Limited)",
        "余额宝":     "Yu'e Bao (Ant Group / Tianhong Fund)",
    }

    # 需要额外说明的账户类型
    SPECIAL_ACCOUNT_NOTES = {
        AccountType.DIGITAL_WALLET: (
            "支付宝/微信零钱的申报义务存在争议，IRS 尚无明确指引。"
            "建议采取保守立场纳入统计。若余额常年较低可单独咨询 CPA。"
        ),
        AccountType.INSURANCE: (
            "仅含有现金价值（Cash Surrender Value）的寿险需申报，"
            "纯保障型保险（定期寿险）无需申报。"
        ),
        AccountType.MUTUAL_FUND: (
            "货币基金（如余额宝）属于 Foreign Mutual Fund，需申报。"
            "同时注意可能触发 PFIC（被动外国投资公司）相关申报。"
        ),
    }

    def normalize_bank_name(self, cn_name: str) -> str:
        """将中文银行名标准化为英文（用于FinCEN 114表格）"""
        for cn, en in self.BANK_NAME_MAP.items():
            if cn in cn_name:
                return en
        return cn_name  # 未匹配则保留原名，提示用户核对

    def check_resident_status(self, status: ResidentStatus) -> FBARVerdict | None:
        """身份检查 — 豁免身份直接返回无需申报"""
        if status in self.EXEMPT_STATUSES:
            return FBARVerdict(
                verdict=FilingVerdict.EXEMPT,
                total_usd=0.0,
                accounts_to_file=[],
                warnings=[
                    "F-1/J-1 豁免个人在美前5年通常不触发 FBAR 义务。",
                    "第6年起若满足实质居留测试（SPT），则申报义务自动产生。",
                    "如有疑问，建议向 CPA 确认您的具体居留天数。",
                ],
                actions=["保留每年在美天数记录，以备日后身份切换时使用。"],
            )
        return None

    def aggregate_balances(
        self, accounts: list[ForeignAccount]
    ) -> tuple[float, list[ForeignAccount]]:
        """
        聚合所有账户年内最高余额（合计口径）
        
        注意: FBAR 使用的是"所有账户在同一天的最高合计值"
        实务中简化为各账户独立峰值相加（保守处理，对用户有利）
        """
        total = sum(a.max_balance_usd for a in accounts)
        reportable = [
            a for a in accounts
            if a.account_type != AccountType.OTHER or a.max_balance_usd > 0
        ]
        return total, reportable

    def build_warnings(
        self, inp: FBARScanInput, total_usd: float
    ) -> list[str]:
        warnings = []

        # 1. 签字权账户
        signatory_accts = [
            a for a in inp.accounts if a.holding_type == HoldingType.SIGNATORY
        ]
        if signatory_accts:
            warnings.append(
                f"您有 {len(signatory_accts)} 个签字权账户（如父母账户）需要申报，"
                "即使资金不属于您本人。"
            )

        # 2. 配偶联合申报
        joint_accts = [
            a for a in inp.accounts if a.holding_type == HoldingType.JOINT
        ]
        if joint_accts and inp.spouse_is_usper:
            warnings.append(
                "配偶也是美国税务居民，共有账户双方均需申报。"
                "可在 FinCEN 114 中勾选 Joint Filer 合并提交。"
            )

        # 3. 特殊账户类型
        for acct in inp.accounts:
            if acct.account_type in self.SPECIAL_ACCOUNT_NOTES:
                note = self.SPECIAL_ACCOUNT_NOTES[acct.account_type]
                if note not in warnings:
                    warnings.append(note)

        # 4. 历史漏报
        if inp.has_prior_missed:
            warnings.append(
                "存在历史年份漏报风险。建议通过 Streamlined Filing Compliance "
                "Procedures 补报，非故意漏报罚款为未申报金额的 5%（境内居民），"
                "境外居民可免罚。请咨询 CPA 后操作。"
            )

        # 5. FATCA 联动提醒
        if total_usd > 50_000:
            warnings.append(
                f"账户总额超过 $50,000，可能同时触发 Form 8938（FATCA）申报义务。"
                "FBAR 与 Form 8938 是两份独立申报，门槛和提交方式不同。"
            )

        return warnings

    def build_actions(self, verdict: FilingVerdict, inp: FBARScanInput) -> list[str]:
        if verdict == FilingVerdict.REQUIRED:
            actions = [
                "收集所有账户的完整账号（非尾号）和支行英文地址。",
                f"使用 FinCEN 2024 年末汇率换算余额（CNY/USD = 7.1786）。",
                "登录 BSA E-Filing 系统（bsaefiling.fincen.treas.gov）。",
                "填写并提交 FinCEN Form 114，截止日期 2025 年 10 月 15 日。",
                "保存提交确认号截图留档备查。",
            ]
        elif verdict == FilingVerdict.BORDERLINE:
            actions = [
                "查阅全年每月账单，确认年内任意一天余额合计是否超过 $10,000。",
                "重点检查春节、国庆前后大额转账的当天余额。",
                "如确认超过门槛，按正常申报流程操作。",
            ]
        else:
            actions = [
                "本年度无申报义务，保留当年账单以备日后查验。",
                "如下一年度账户余额有较大变化，建议重新自查。",
            ]
        return actions

    def evaluate(self, inp: FBARScanInput) -> FBARVerdict:
        """主入口：执行完整 FBAR 申报义务判断"""

        # Step 1: 身份豁免检查
        exempt_result = self.check_resident_status(inp.resident_status)
        if exempt_result:
            return exempt_result

        # Step 2: 余额聚合
        total_usd, reportable_accounts = self.aggregate_balances(inp.accounts)

        # Step 3: 阈值判断
        if total_usd > self.FILING_THRESHOLD:
            verdict = FilingVerdict.REQUIRED
        elif total_usd > self.FILING_THRESHOLD * 0.8:  # $8,000 - $10,000 → 警示区
            verdict = FilingVerdict.BORDERLINE
        else:
            verdict = FilingVerdict.NOT_REQUIRED

        # Step 4: 构建结果
        warnings = self.build_warnings(inp, total_usd)
        actions  = self.build_actions(verdict, inp)

        return FBARVerdict(
            verdict=verdict,
            total_usd=round(total_usd, 2),
            excess_usd=round(max(total_usd - self.FILING_THRESHOLD, 0), 2),
            accounts_to_file=reportable_accounts if verdict == FilingVerdict.REQUIRED else [],
            warnings=warnings,
            actions=actions,
            prior_year_risk=inp.has_prior_missed,
        )


# ── 快速测试 ──────────────────────────────────────────────

if __name__ == "__main__":
    engine = FBARRulesEngine()

    # 测试场景：绿卡持有者，3个国内账户，合计超过门槛
    test_input = FBARScanInput(
        tax_year=2024,
        resident_status=ResidentStatus.GREEN_CARD,
        accounts=[
            ForeignAccount(
                institution_cn="招商银行",
                institution_en=engine.normalize_bank_name("招商银行"),
                account_type=AccountType.BANK,
                max_balance_cny=52_400,
                max_balance_usd=7_299.0,
                last4="6821",
            ),
            ForeignAccount(
                institution_cn="工商银行",
                institution_en=engine.normalize_bank_name("工商银行"),
                account_type=AccountType.BANK,
                max_balance_cny=38_100,
                max_balance_usd=5_308.0,
                last4="3307",
            ),
            ForeignAccount(
                institution_cn="支付宝",
                institution_en=engine.normalize_bank_name("余额宝"),
                account_type=AccountType.MUTUAL_FUND,
                max_balance_cny=12_600,
                max_balance_usd=1_755.0,
            ),
        ],
        has_prior_missed=False,
        spouse_is_usper=False,
    )

    result = engine.evaluate(test_input)
    print(f"判断结果: {result.verdict.value}")
    print(f"合计金额: ${result.total_usd:,.2f}")
    print(f"超过门槛: ${result.excess_usd:,.2f}")
    print(f"\n警告 ({len(result.warnings)}):")
    for w in result.warnings:
        print(f"  · {w}")
    print(f"\n操作步骤:")
    for i, a in enumerate(result.actions, 1):
        print(f"  {i}. {a}")
