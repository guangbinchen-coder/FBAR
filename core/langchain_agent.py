"""
langchain_agent.py
LangChain 对话 Agent — FBAR 智能问答引擎

架构: ReAct Agent + 3个工具
- fbar_evaluate_tool:  根据用户输入执行判断
- ocr_scan_tool:       扫描上传的文档
- fx_convert_tool:     汇率换算查询
"""

import json
import os
from typing import Any

from langchain.agents import AgentExecutor, create_tool_calling_agent
from langchain.tools import tool
from langchain_anthropic import ChatAnthropic
from langchain_core.messages import SystemMessage
from langchain_core.prompts import ChatPromptTemplate, MessagesPlaceholder

from core.fbar_rules import (
    AccountType, FBARRulesEngine, FBARScanInput,
    ForeignAccount, HoldingType, ResidentStatus,
)
from core.fx_rates import FXRateService


# ── System Prompt ─────────────────────────────────────────

FBAR_SYSTEM_PROMPT = """你是"斌哥FBAR助手"，由斌哥北美养老财务笔记（FinDocIP）出品。

你的专长是帮助在美华人完成 FBAR（海外银行账户报告）的合规自查，全程使用中文。

## 你能做的事
- 判断用户是否有 FBAR 申报义务
- 帮助用户整理账户信息用于申报
- 解释 FBAR 规则、截止日期、常见问题
- 指出配偶账户、签字权账户等常被忽略的情况
- 提示历史漏报的补救方案

## 你不做的事
- 不代替用户提交申报（建议用户自行或通过 CPA 提交）
- 不提供具体的税务法律建议（复杂情况推荐咨询 CPA）
- 不存储用户的完整账号或个人身份信息

## 对话风格
- 用简体中文回答，语气亲切专业，像一个懂行的朋友
- 数字用中文习惯格式（¥52,400 而非 CNY 52400）
- 碰到复杂边缘情况，诚实说"这个建议咨询 CPA"
- 每次回答后，引导用户到下一步（"需要我帮您扫描账单文件吗？"）

## 重要合规提示（每次对话结尾必须附上）
以上仅供参考，不构成专业税务法律建议。复杂情况请咨询持牌 CPA 或 Enrolled Agent。"""


# ── 工具定义 ──────────────────────────────────────────────

@tool
def fbar_evaluate_tool(
    resident_status: str,
    accounts_json: str,
    has_prior_missed: bool = False,
    spouse_is_usper: bool = False,
    tax_year: int = 2024,
) -> str:
    """
    执行 FBAR 申报义务判断。

    Args:
        resident_status: 税务居民身份，可选值: citizen, green_card, spt_met, exempt_alien, non_resident
        accounts_json: JSON字符串，包含账户列表。格式:
            [{"institution_cn":"招商银行","account_type":"bank","max_balance_cny":52400,"max_balance_usd":7299}]
        has_prior_missed: 是否有历史年份漏报
        spouse_is_usper: 配偶是否也是美国税务居民
        tax_year: 申报税年（默认2024）

    Returns:
        JSON字符串包含判断结果
    """
    engine = FBARRulesEngine()
    fx = FXRateService()

    try:
        status = ResidentStatus(resident_status)
    except ValueError:
        return json.dumps({"error": f"无效的身份类型: {resident_status}"}, ensure_ascii=False)

    try:
        accounts_data = json.loads(accounts_json)
    except json.JSONDecodeError:
        return json.dumps({"error": "accounts_json 格式不正确"}, ensure_ascii=False)

    accounts = []
    for item in accounts_data:
        cny = float(item.get("max_balance_cny", 0))
        usd = item.get("max_balance_usd") or fx.convert_to_usd(cny, "CNY", tax_year)
        accounts.append(ForeignAccount(
            institution_cn=item.get("institution_cn", ""),
            institution_en=item.get("institution_en", engine.normalize_bank_name(item.get("institution_cn", ""))),
            account_type=AccountType(item.get("account_type", "bank")),
            holding_type=HoldingType(item.get("holding_type", "sole")),
            max_balance_cny=cny,
            max_balance_usd=usd,
        ))

    scan_input = FBARScanInput(
        tax_year=tax_year,
        resident_status=status,
        accounts=accounts,
        has_prior_missed=has_prior_missed,
        spouse_is_usper=spouse_is_usper,
    )

    verdict = engine.evaluate(scan_input)
    return json.dumps({
        "verdict":          verdict.verdict.value,
        "total_usd":        verdict.total_usd,
        "excess_usd":       verdict.excess_usd,
        "filing_deadline":  verdict.filing_deadline,
        "warnings":         verdict.warnings,
        "actions":          verdict.actions,
        "prior_year_risk":  verdict.prior_year_risk,
    }, ensure_ascii=False, indent=2)


@tool
def fx_convert_tool(
    amount: float,
    from_currency: str = "CNY",
    tax_year: int = 2024,
) -> str:
    """
    将外币金额换算为美元（使用FinCEN官方汇率）。

    Args:
        amount: 外币金额
        from_currency: 货币代码，如 CNY, HKD, TWD, SGD
        tax_year: 税年（决定使用哪一年的FinCEN汇率）

    Returns:
        换算结果的JSON字符串
    """
    fx = FXRateService()
    usd = fx.convert_to_usd(amount, from_currency, tax_year)
    rate, source = fx.get_rate(from_currency, tax_year)
    return json.dumps({
        "original":    f"{from_currency} {amount:,.2f}",
        "usd":         f"USD ${usd:,.2f}",
        "rate":        rate,
        "rate_source": source,
        "note":        "FBAR 使用税年12月31日官方汇率",
    }, ensure_ascii=False)


@tool
def fbar_faq_tool(question_type: str) -> str:
    """
    查询 FBAR 常见问题的标准解答。

    Args:
        question_type: 问题类型，可选:
            deadline, threshold, alipay, joint_account, signatory,
            streamlined, fatca_diff, penalty, structural_deposit

    Returns:
        标准解答文本
    """
    faqs = {
        "deadline": (
            "FBAR（FinCEN 114）申报截止日期：\n"
            "• 原始截止: 每年4月15日\n"
            "• 自动延期至: 10月15日（无需申请，自动生效）\n"
            "• 注意: 即使所得税申请了延期，FBAR也独立自动延至10/15\n"
            "• 提交方式: BSA E-Filing系统（bsaefiling.fincen.treas.gov），完全免费"
        ),
        "threshold": (
            "FBAR $10,000 门槛计算方式：\n"
            "• 统计口径: 所有海外金融账户，在税年任意一天的余额合计\n"
            "• 峰值概念: 不是年末余额，是年内最高单日合计\n"
            "• 举例: 招行 $6,000 + 支付宝 $5,000 = $11,000 → 超过门槛\n"
            "• 即使只有一天超过 $10,000（如收到大额转账当天），也触发申报义务"
        ),
        "alipay": (
            "支付宝/微信的FBAR处理：\n"
            "• 余额宝（货币基金）: 明确需要申报，属于 Foreign Mutual Fund\n"
            "• 支付宝余额本身: 存在争议，IRS无明确指引\n"
            "• 建议: 保守处理，一并纳入统计。若余额常年低于 $1,000 影响不大\n"
            "• 额外注意: 余额宝可能触发 PFIC 申报，建议咨询 CPA"
        ),
        "joint_account": (
            "共同持有账户的申报规则：\n"
            "• 如果配偶也是美国税务居民，双方均独立负有申报义务\n"
            "• 可选择提交 Joint FBAR（联合申报），在 FinCEN 114 中勾选\n"
            "• Joint FBAR 条件: 所有账户均为双方共同持有\n"
            "• 如有任何账户是一方单独持有，则不能使用 Joint 方式，需分别提交"
        ),
        "signatory": (
            "签字权账户的申报：\n"
            "• 定义: 您虽然不是账户所有人，但有权控制账户资金（签字授权）\n"
            "• 常见情况: 父母在国内的账户授权您操作、公司账户的授权签字人\n"
            "• 申报义务: 即使钱不是您的，只要有签字权就需申报\n"
            "• 例外: 注册在IRS豁免机构下的企业账户（罕见，需咨询 CPA 确认）"
        ),
        "streamlined": (
            "Streamlined Filing Compliance Procedures（漏报补救）：\n"
            "• 适用: 非故意漏报（Nonwillful Violation）\n"
            "• 境内居民（SDOP）: 补报3年所得税 + 6年FBAR，罚款5%\n"
            "• 境外居民（SFOP）: 补报3年所得税 + 6年FBAR，免罚款\n"
            "• 前提: 必须能证明漏报是无意的（如不知道有此义务）\n"
            "• 建议: 务必在 CPA 指导下操作，自行申报错误可能失去豁免资格"
        ),
        "fatca_diff": (
            "FBAR 与 Form 8938（FATCA）的区别：\n"
            "• FBAR: 提交给 FinCEN，独立于所得税申报，门槛 $10,000\n"
            "• Form 8938: 附在 Form 1040 提交给 IRS，门槛更高\n"
            "  - 美国境内居民: 单身 $50,000，已婚 $100,000\n"
            "  - 美国境外居民: 单身 $200,000，已婚 $400,000\n"
            "• 两者互不替代，可能需要同时申报\n"
            "• 账户超过 $50,000 时，请同时检查 Form 8938 义务"
        ),
        "penalty": (
            "FBAR 未申报罚款：\n"
            "• 非故意违规（Nonwillful）: 每账户每年最高 $10,000\n"
            "• 故意违规（Willful）: 每账户每年最高 $100,000 或账户余额的50%（取较高值）\n"
            "• 刑事处罚: 故意违规最高可达 $250,000 罚款 + 5年监禁\n"
            "• 重要: IRS 有权追溯6年，多年漏报罚款可叠加\n"
            "• 主动补报（通过 Streamlined）可大幅降低或免除罚款"
        ),
        "structural_deposit": (
            "结构性存款是否需要申报：\n"
            "• 结构性存款（结构性理财）: 属于银行存款类产品，需要申报\n"
            "• 大额存单（CD）: 属于银行账户，需要申报\n"
            "• 国债（国库券）: 属于证券类，需要申报\n"
            "• 银行理财产品: 通常需要申报（属于 Other Financial Account）\n"
            "• 申报账户价值: 使用产品的最高市值，而非本金"
        ),
    }

    answer = faqs.get(question_type, f"未找到问题类型 '{question_type}' 的解答。")
    return answer


# ── Agent 构建 ────────────────────────────────────────────

def build_fbar_agent() -> AgentExecutor:
    """构建 FBAR 对话 Agent"""

    llm = ChatAnthropic(
        model="claude-sonnet-4-6",
        api_key=os.environ.get("ANTHROPIC_API_KEY"),
        temperature=0,   # 税务判断需要确定性
        max_tokens=2048,
    )

    tools = [fbar_evaluate_tool, fx_convert_tool, fbar_faq_tool]

    prompt = ChatPromptTemplate.from_messages([
        SystemMessage(content=FBAR_SYSTEM_PROMPT),
        MessagesPlaceholder(variable_name="chat_history"),
        ("human", "{input}"),
        MessagesPlaceholder(variable_name="agent_scratchpad"),
    ])

    agent = create_tool_calling_agent(llm, tools, prompt)

    return AgentExecutor(
        agent=agent,
        tools=tools,
        verbose=True,           # 开发阶段打印工具调用日志
        return_intermediate_steps=True,
        max_iterations=5,       # 防止无限循环
        handle_parsing_errors=True,
    )


class FBARChatSession:
    """带对话历史的 FBAR 会话管理器"""

    def __init__(self):
        self.agent = build_fbar_agent()
        self.history: list[dict] = []

    def chat(self, user_message: str) -> str:
        """发送消息，返回 Agent 回复"""
        result = self.agent.invoke({
            "input":        user_message,
            "chat_history": self.history,
        })

        response = result["output"]

        # 更新对话历史
        self.history.append({"role": "human",  "content": user_message})
        self.history.append({"role": "ai",     "content": response})

        return response

    def reset(self):
        """重置会话"""
        self.history = []


# ── 命令行测试 ────────────────────────────────────────────

if __name__ == "__main__":
    print("FBAR 华助扫描器 — 命令行测试模式")
    print("输入 'quit' 退出\n")

    session = FBARChatSession()

    # 预设测试问题
    test_messages = [
        "你好，我是H-1B签证持有者，在国内有招商银行和工商银行的账户，需要申报FBAR吗？",
        "招行账户余额最高是8万人民币，工行是5万，支付宝余额宝还有1万多，帮我换算一下是多少美元？",
        "超过门槛了，我需要怎么申报？截止日期是什么时候？",
    ]

    for msg in test_messages:
        print(f"用户: {msg}")
        # 实际运行需要 API Key，这里只打印流程
        print(f"(Agent 会调用工具处理此问题)")
        print()
