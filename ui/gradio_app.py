"""
gradio_app.py
FBAR 华助扫描器 — Gradio Web 前端

快速 MVP：1-2天可上线，支持：
- 对话式问答（LangChain Agent）
- 文档上传 + OCR 扫描（Claude Vision）
- 账户数据整理展示
- 申报摘要生成

运行: python ui/gradio_app.py
"""

import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

import gradio as gr
import pandas as pd

from core.fbar_rules import (
    AccountType, FBARRulesEngine, FBARScanInput,
    ForeignAccount, FilingVerdict, ResidentStatus,
)
from core.fx_rates import FXRateService

# ── 全局实例 ──────────────────────────────────────────────

engine = FBARRulesEngine()
fx_service = FXRateService()

# 会话状态（Gradio State 管理）
def make_initial_state():
    return {
        "accounts":        [],   # list[dict]
        "resident_status": None,
        "verdict":         None,
        "chat_history":    [],
        "has_api_key":     bool(os.environ.get("ANTHROPIC_API_KEY")),
    }


# ── 核心函数 ──────────────────────────────────────────────

def check_eligibility(status: str, cny_total: float, state: dict):
    """Step 1: 资格初步判断"""
    status_map = {
        "公民 / 绿卡持有者":            "green_card",
        "H-1B / L-1 / O-1（通过SPT）":  "spt_met",
        "F-1 / OPT（豁免身份）":         "exempt_alien",
        "刚登陆，居留天数不确定":         "non_resident",
    }
    rs = ResidentStatus(status_map.get(status, "green_card"))

    usd = fx_service.convert_to_usd(cny_total, "CNY", 2024)
    rate, source = fx_service.get_rate("CNY", 2024)

    state["resident_status"] = rs.value

    if rs in {ResidentStatus.EXEMPT_ALIEN, ResidentStatus.NON_RESIDENT}:
        result_text = (
            "✅ 根据您的身份，本年度暂无 FBAR 申报义务。\n\n"
            "注意：F-1 豁免期结束后（通常第6年），申报义务将自动触发。"
        )
        verdict_color = "green"
    elif usd > 10_000:
        result_text = (
            f"⚠️ 需要申报 FBAR\n\n"
            f"您输入的余额 ¥{cny_total:,.0f} ≈ **${usd:,.2f}**（汇率：{rate}）\n"
            f"超过 $10,000 门槛，您有 FBAR 申报义务。\n\n"
            f"请继续上传账单文件，完成账户数据整理。"
        )
        verdict_color = "red"
        state["verdict"] = "required"
    elif usd > 8_000:
        result_text = (
            f"⚡ 接近门槛，需进一步确认\n\n"
            f"¥{cny_total:,.0f} ≈ **${usd:,.2f}**（汇率：{rate}）\n"
            f"接近 $10,000 门槛，请确认年内是否有任意一天超过 $10,000。\n"
            f"重点检查春节、国庆前后大额转入的当天余额。"
        )
        verdict_color = "orange"
    else:
        result_text = (
            f"✅ 当前余额低于申报门槛\n\n"
            f"¥{cny_total:,.0f} ≈ **${usd:,.2f}**（汇率：{rate}）\n"
            f"低于 $10,000，暂无申报义务。\n"
            f"如还有其他账户，请将所有账户余额合计后重新输入。"
        )
        verdict_color = "green"

    return result_text, state


def process_uploaded_file(file_obj, state: dict):
    """Step 2: 处理上传的文件（OCR 扫描）"""
    if not state.get("has_api_key"):
        return (
            "⚠️ 未配置 API Key，文档扫描功能暂不可用。\n"
            "请在 .env 文件中配置 ANTHROPIC_API_KEY 后重启。",
            pd.DataFrame(),
            state,
        )

    if file_obj is None:
        return "请先上传文件。", pd.DataFrame(), state

    try:
        from core.ocr_agent import OCRAgent
        agent = OCRAgent()

        status_msg = "正在扫描文档，请稍候…"

        # 保存临时文件
        suffix = Path(file_obj.name).suffix
        with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
            tmp.write(file_obj.read() if hasattr(file_obj, 'read') else open(file_obj, 'rb').read())
            tmp_path = tmp.name

        accounts, raw_result = agent.scan_and_evaluate(tmp_path, tax_year=2024)
        os.unlink(tmp_path)  # 清理临时文件

        # 更新状态
        state["accounts"] = [
            {
                "institution_cn": a.institution_cn,
                "institution_en": a.institution_en,
                "account_type":   a.account_type.value,
                "max_balance_cny": a.max_balance_cny,
                "max_balance_usd": a.max_balance_usd,
                "last4":          a.last4,
            }
            for a in accounts
        ]

        # 构建展示表格
        df = pd.DataFrame([
            {
                "账户":         f"{a.institution_cn}{'尾号'+a.last4 if a.last4 else ''}",
                "类型":         {"bank":"银行","securities":"证券","mutual_fund":"基金",
                                "insurance":"保险","digital_wallet":"钱包"}.get(a.account_type.value,"其他"),
                "最高余额(CNY)": f"¥{a.max_balance_cny:,.0f}",
                "最高余额(USD)": f"${a.max_balance_usd:,.2f}",
                "置信度":       f"{raw_result.get('scan_confidence', 0)*100:.0f}%",
            }
            for a in accounts
        ])

        total_usd = sum(a.max_balance_usd for a in accounts)
        warnings = raw_result.get("warnings", [])
        missing  = raw_result.get("missing_fields", [])

        summary = (
            f"✅ 扫描完成，识别到 {len(accounts)} 个账户\n\n"
            f"合计峰值：**${total_usd:,.2f}**\n"
            f"{'⚠️ 超过申报门槛，需要申报 FBAR' if total_usd > 10000 else '✅ 低于申报门槛'}\n"
        )
        if missing:
            summary += f"\n⚡ 以下字段需手动补充：{', '.join(missing)}"
        if warnings:
            summary += "\n\n注意事项：\n" + "\n".join(f"• {w}" for w in warnings)

        return summary, df, state

    except Exception as e:
        return f"扫描出错：{str(e)}\n\n请检查文件格式或联系支持。", pd.DataFrame(), state


def run_full_evaluation(state: dict):
    """Step 3: 基于已有账户数据执行完整判断"""
    if not state.get("accounts"):
        return "请先完成文档扫描，或在下方手动添加账户信息。", state

    rs = ResidentStatus(state.get("resident_status", "green_card"))
    accounts = [
        ForeignAccount(
            institution_cn=a["institution_cn"],
            institution_en=a["institution_en"],
            account_type=AccountType(a["account_type"]),
            max_balance_cny=a["max_balance_cny"],
            max_balance_usd=a["max_balance_usd"],
        )
        for a in state["accounts"]
    ]

    scan_input = FBARScanInput(
        tax_year=2024,
        resident_status=rs,
        accounts=accounts,
    )
    verdict = engine.evaluate(scan_input)
    state["verdict"] = verdict.verdict.value

    # 格式化输出
    verdict_emoji = {"required":"🔴","not_required":"🟢","borderline":"🟡","exempt":"🟢"}
    lines = [
        f"{verdict_emoji.get(verdict.verdict.value, '❓')} **判断结果：{verdict.verdict.value}**\n",
        f"账户合计：**${verdict.total_usd:,.2f}**",
        f"申报截止：{verdict.filing_deadline}\n",
    ]

    if verdict.warnings:
        lines.append("**注意事项：**")
        lines.extend(f"• {w}" for w in verdict.warnings)
        lines.append("")

    if verdict.actions:
        lines.append("**操作步骤：**")
        lines.extend(f"{i+1}. {a}" for i, a in enumerate(verdict.actions))

    lines.append("\n---\n*以上仅供参考，不构成专业税务建议。复杂情况请咨询 CPA。*")

    return "\n".join(lines), state


def chat_with_agent(message: str, history: list, state: dict):
    """对话 Agent（有 API Key 时用 LangChain，否则用规则引擎回答常见问题）"""
    if not message.strip():
        return history, state

    if state.get("has_api_key"):
        try:
            from core.langchain_agent import FBARChatSession
            if "chat_session" not in state:
                state["chat_session"] = FBARChatSession()
            session = state["chat_session"]
            response = session.chat(message)
        except Exception as e:
            response = f"Agent 出错：{e}\n\n请检查 API Key 配置。"
    else:
        # 无 API Key 的简化回答
        response = simple_faq_response(message)

    history.append([message, response])
    return history, state


def simple_faq_response(message: str) -> str:
    """无 API Key 时的简化 FAQ 回答"""
    msg = message.lower()
    if "截止" in msg or "deadline" in msg:
        return "FBAR 申报截止日期：原始截止 4月15日，自动延期至 **10月15日**，无需额外申请。提交方式：BSA E-Filing 系统（免费）。"
    elif "罚款" in msg or "penalty" in msg:
        return "未申报罚款：非故意违规每账户每年最高 $10,000；故意违规最高 $100,000 或账户余额50%（取较高值）。主动通过 Streamlined 程序补报可大幅降低罚款。"
    elif "支付宝" in msg or "微信" in msg:
        return "支付宝余额宝（货币基金）需要申报；支付宝余额本身存在争议，建议保守处理纳入统计。"
    elif "配偶" in msg:
        return "配偶也是美国税务居民时，共有账户双方均有申报义务，可提交 Joint FBAR 合并申报。"
    elif "漏报" in msg or "补报" in msg:
        return "历史漏报可通过 Streamlined Filing Compliance Procedures 补救。境内居民罚款5%，境外居民可免罚。务必在 CPA 指导下操作。"
    else:
        return (
            "您好！我是 FBAR 华助助手。您可以问我：\n"
            "• FBAR 截止日期是什么时候？\n"
            "• 支付宝/余额宝需要申报吗？\n"
            "• 漏报了怎么补救？\n"
            "• 配偶账户怎么处理？\n\n"
            "配置 ANTHROPIC_API_KEY 后可解锁完整 AI 对话功能。"
        )


# ── Gradio UI 构建 ────────────────────────────────────────

def build_ui():
    with gr.Blocks(
        title="FBAR 华助扫描器",
        theme=gr.themes.Soft(
            primary_hue="blue",
            neutral_hue="slate",
            font=["PingFang SC", "Microsoft YaHei", "sans-serif"],
        ),
        css="""
        .header-text { text-align: center; margin-bottom: 1rem; }
        .disclaimer { font-size: 0.8rem; color: #888; margin-top: 1rem; }
        """
    ) as demo:

        state = gr.State(make_initial_state)

        # ── 头部 ──
        gr.Markdown("""
        # FBAR 华助扫描器
        **斌哥北美养老财务笔记 · FinDocIP**  
        帮助在美华人快速完成 FBAR（海外账户报告）合规自查
        """, elem_classes="header-text")

        with gr.Tabs():

            # ── Tab 1: 资格判断 ──
            with gr.Tab("① 资格判断"):
                with gr.Row():
                    with gr.Column():
                        status_radio = gr.Radio(
                            choices=[
                                "公民 / 绿卡持有者",
                                "H-1B / L-1 / O-1（通过SPT）",
                                "F-1 / OPT（豁免身份）",
                                "刚登陆，居留天数不确定",
                            ],
                            label="您的美国税务身份",
                            value="公民 / 绿卡持有者",
                        )
                        cny_input = gr.Number(
                            label="海外账户年内最高余额合计（人民币）",
                            placeholder="例如：103000",
                            minimum=0,
                        )
                        check_btn = gr.Button("快速判断", variant="primary")

                    with gr.Column():
                        eligibility_output = gr.Markdown("填写左侧信息后点击判断")

                check_btn.click(
                    fn=check_eligibility,
                    inputs=[status_radio, cny_input, state],
                    outputs=[eligibility_output, state],
                )

            # ── Tab 2: 文档扫描 ──
            with gr.Tab("② 文档扫描"):
                gr.Markdown("上传中国银行对账单（PDF/截图），AI 自动提取账户信息")
                with gr.Row():
                    with gr.Column():
                        file_input = gr.File(
                            label="上传对账单",
                            file_types=[".pdf", ".png", ".jpg", ".jpeg"],
                        )
                        scan_btn = gr.Button("开始扫描", variant="primary")
                    with gr.Column():
                        scan_output = gr.Markdown("上传文件后点击扫描")

                scan_table = gr.DataFrame(
                    label="识别到的账户",
                    interactive=False,
                )

                scan_btn.click(
                    fn=process_uploaded_file,
                    inputs=[file_input, state],
                    outputs=[scan_output, scan_table, state],
                )

            # ── Tab 3: 完整评估 ──
            with gr.Tab("③ 完整评估"):
                gr.Markdown("基于扫描结果生成完整 FBAR 申报义务评估报告")
                eval_btn = gr.Button("生成评估报告", variant="primary", size="lg")
                eval_output = gr.Markdown()

                eval_btn.click(
                    fn=run_full_evaluation,
                    inputs=[state],
                    outputs=[eval_output, state],
                )

            # ── Tab 4: 智能问答 ──
            with gr.Tab("④ 智能问答"):
                gr.Markdown("用中文提问任何 FBAR 相关问题")
                chatbot = gr.Chatbot(height=400, label="FBAR 助手")
                with gr.Row():
                    chat_input = gr.Textbox(
                        placeholder="例如：支付宝余额宝需要申报吗？",
                        label="",
                        scale=4,
                    )
                    send_btn = gr.Button("发送", variant="primary", scale=1)

                # 预设常见问题快捷按钮
                with gr.Row():
                    for q in ["申报截止日期", "漏报怎么补救", "支付宝算吗", "配偶账户"]:
                        gr.Button(q, size="sm").click(
                            fn=lambda x=q: x,
                            outputs=chat_input,
                        )

                send_btn.click(
                    fn=chat_with_agent,
                    inputs=[chat_input, chatbot, state],
                    outputs=[chatbot, state],
                ).then(lambda: "", outputs=chat_input)

                chat_input.submit(
                    fn=chat_with_agent,
                    inputs=[chat_input, chatbot, state],
                    outputs=[chatbot, state],
                ).then(lambda: "", outputs=chat_input)

        # ── 底部免责声明 ──
        gr.Markdown(
            "⚖️ **免责声明**：以上内容仅供参考，不构成专业税务或法律建议。"
            "复杂情况（历史漏报、FATCA 联动、多国资产）请咨询持牌 CPA 或 Enrolled Agent。",
            elem_classes="disclaimer",
        )

    return demo


# ── 启动 ──────────────────────────────────────────────────

if __name__ == "__main__":
    api_key = os.environ.get("ANTHROPIC_API_KEY", "")
    if not api_key:
        print("⚠️  未检测到 ANTHROPIC_API_KEY，文档扫描和智能问答功能将使用简化模式")
        print("   请在 .env 文件中配置 API Key 后重启\n")

    demo = build_ui()
    demo.launch(
        server_name="0.0.0.0",
        server_port=int(os.environ.get("PORT", 7860)),
        share=False,          # 设为 True 可生成公网链接（测试用）
        show_error=True,
    )
