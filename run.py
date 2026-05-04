"""
FBAR 华助扫描器 · run.py
启动命令：python run.py
"""

import os
import sys
import argparse
import base64

# ── 自动加载 .env ─────────────────────────────────────────
def load_env():
    env_path = os.path.join(os.path.dirname(__file__), ".env")
    if os.path.exists(env_path):
        with open(env_path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    os.environ.setdefault(k.strip(), v.strip())

load_env()

import anthropic
import gradio as gr
import tempfile, datetime

FINCEN_RATE   = 7.1786
THRESHOLD_USD = 10_000.0

SYSTEM_PROMPT = """你是「FBAR 华助扫描器」，专门帮助在美华人判断是否需要申报 FBAR（FinCEN 114）。
1. 根据用户提供的境外账户信息，判断是否触发申报义务（阈值：年内任意一天合计超过 $10,000）
2. 用简明中文解释申报规则、截止日期（4月15日，可自动延期至10月15日）、申报方式（BSA E-Filing）
3. 列出常见误区：联名账户、签字权账户、加密货币
4. 提醒用户：本工具仅供教育参考，复杂情况建议咨询持牌 CPA 或 Enrolled Agent
回答风格：专业、简洁、友善，使用中文，数字保留英文格式。"""

SCAN_PROMPT = """请从图片或PDF中提取银行账户信息，只返回 JSON，格式如下：
{"accounts":[{"bank":"银行名","account_type":"账户类型","balance_cny":数字,"balance_usd":数字}],"total_usd":数字,"needs_fbar":true或false,"notes":"说明"}
如无法识别返回 {"error":"无法识别"}"""


# ── Tab 1 ────────────────────────────────────────────────
def step1_check(identity, cny_amount):
    usd = cny_amount / FINCEN_RATE
    exempt = ["F-1 / OPT（前5年豁免）", "非居民（刚登陆，天数未到）"]
    usd_line = f"**换算结果：¥{cny_amount:,.0f} ≈ ${usd:,.2f} USD**\n\n汇率：CNY/USD = {FINCEN_RATE}"

    if identity in exempt:
        return usd_line, f"### 🟡 暂时豁免\n**{identity}** 目前可能不触发申报义务，但建议每年重新确认身份状态，并咨询持牌 CPA。"

    if usd > THRESHOLD_USD:
        verdict = f"""### 🔴 需要申报 FBAR
**合计 ${usd:,.2f} USD，超过 $10,000 阈值。**

- **表格**：FinCEN Form 114
- **截止**：4月15日（可延至10月15日）
- **方式**：BSA E-Filing（免费在线）
- **罚款**：非故意漏报最高 $10,000/年"""
    else:
        verdict = f"""### 🟢 无需申报
**合计 ${usd:,.2f} USD，未超过 $10,000 阈值。**

提醒：阈值按年内**任意一天**峰值计算，如年中曾超过仍需申报。"""

    return usd_line, verdict


# ── Tab 2 ────────────────────────────────────────────────
def process_uploaded_file(file, state):
    if file is None:
        return "请先上传文件", None, state

    has_key = bool(os.environ.get("ANTHROPIC_API_KEY", "").strip())

    if not has_key:
        import pandas as pd
        demo = [
            {"bank": "招商银行", "account_type": "储蓄卡", "balance_cny": 85000, "balance_usd": round(85000/FINCEN_RATE,2)},
            {"bank": "支付宝",   "account_type": "余额宝", "balance_cny": 32000, "balance_usd": round(32000/FINCEN_RATE,2)},
        ]
        total = sum(a["balance_usd"] for a in demo)
        state = state or {}
        state.update({"accounts": demo, "total_usd": total, "needs_fbar": total > THRESHOLD_USD})
        return f"【演示】识别到 {len(demo)} 个账户，合计 ${total:,.2f} USD", pd.DataFrame(demo), state

    try:
        import json, pandas as pd
        client = anthropic.Anthropic()
        file_path = file.name if hasattr(file, "name") else file
        with open(file_path, "rb") as f:
            data = base64.b64encode(f.read()).decode()
        ext = os.path.splitext(file_path)[-1].lower()
        if ext == ".pdf":
            content = [{"type":"document","source":{"type":"base64","media_type":"application/pdf","data":data}}, {"type":"text","text":SCAN_PROMPT}]
        else:
            mt = "image/jpeg" if ext in [".jpg",".jpeg"] else "image/png"
            content = [{"type":"image","source":{"type":"base64","media_type":mt,"data":data}}, {"type":"text","text":SCAN_PROMPT}]

        resp = client.messages.create(model="claude-haiku-4-5-20251001", max_tokens=1024, messages=[{"role":"user","content":content}])
        raw = resp.content[0].text.strip()
        # 清除 markdown 代码块包裹
        if raw.startswith("```"):
            raw = raw.split("```")[1]
            if raw.startswith("json"):
                raw = raw[4:]
        raw = raw.strip()
        result = json.loads(raw)
        if "error" in result:
            return f"❌ {result['error']}", None, state

        accounts = result.get("accounts", [])
        total_usd = result.get("total_usd", 0)
        state = state or {}
        state.update({"accounts": accounts, "total_usd": total_usd, "needs_fbar": result.get("needs_fbar", False)})
        verdict = "🔴 超过阈值，需要申报" if state["needs_fbar"] else "🟢 未超过阈值，无需申报"
        return f"识别到 {len(accounts)} 个账户，合计 **${total_usd:,.2f} USD**\n\n{verdict}", pd.DataFrame(accounts) if accounts else None, state
    except Exception as e:
        return f"❌ 出错：{e}", None, state


# ── Tab 3 ────────────────────────────────────────────────
def run_full_evaluation(state):
    state = state or {}
    accounts  = state.get("accounts", [])
    total_usd = state.get("total_usd", 0)
    needs     = state.get("needs_fbar", False)

    if not accounts:
        return "⚠️ 请先在「文档扫描」上传账单，或在「余额快算」输入金额。", state

    acct_list = "\n".join([f"- {a.get('bank','')} {a.get('account_type','')}：¥{a.get('balance_cny',0):,.0f} ≈ ${a.get('balance_usd',0):,.2f}" for a in accounts])
    verdict_str = "需要申报 FBAR" if needs else "无需申报 FBAR"

    has_key = bool(os.environ.get("ANTHROPIC_API_KEY","").strip())
    if not has_key:
        steps = "1. 登录 BSA E-Filing 完成申报\n2. 截止：4月15日（可延至10月15日）" if needs else "1. 本年度无需申报\n2. 建议留存本次自查记录"
        return f"## 📋 FBAR 评估报告（演示）\n\n### 账户汇总\n{acct_list}\n\n**合计：${total_usd:,.2f} USD**\n\n### 结论：{verdict_str}\n\n### 下一步\n{steps}\n\n---\n*演示模式*", state

    try:
        client = anthropic.Anthropic()
        resp = client.messages.create(
            model="claude-haiku-4-5-20251001", max_tokens=1500, system=SYSTEM_PROMPT,
            messages=[{"role":"user","content":f"请根据以下信息生成完整中文 FBAR 评估报告：\n账户：\n{acct_list}\n合计：${total_usd:,.2f} USD\n结论：{verdict_str}\n包含：汇总、申报义务判断、步骤建议、免责声明。"}]
        )
        return resp.content[0].text, state
    except Exception as e:
        return f"❌ 出错：{e}", state


# ── Tab 4 ────────────────────────────────────────────────
def chat_with_agent(message, history, state):
    history = history or []
    state = state or {}
    has_key = bool(os.environ.get("ANTHROPIC_API_KEY","").strip())
    reply = ""
    if not has_key:
        reply = "【演示模式】请告诉我您的境外账户情况，我来帮您判断是否需要申报 FBAR。（请配置 .env 中的 API Key 使用完整功能）"
    else:
        try:
            client = anthropic.Anthropic()
            messages = []
            for item in history:
                if isinstance(item, dict):
                    role = item.get("role","")
                    cont = item.get("content","")
                    if role in ("user","assistant") and cont:
                        messages.append({"role": role, "content": cont})
                else:
                    u, a = item
                    messages.append({"role":"user","content":u})
                    if a: messages.append({"role":"assistant","content":a})
            messages.append({"role":"user","content":message})
            resp = client.messages.create(model="claude-haiku-4-5-20251001", max_tokens=1024, system=SYSTEM_PROMPT, messages=messages)
            reply = resp.content[0].text
        except Exception as e:
            reply = f"❌ 出错：{e}"
    history.append({"role":"user","content":message})
    history.append({"role":"assistant","content":reply})
    return history, state



# ── 环境检查 ──────────────────────────────────────────────
def check_environment():
    key = os.environ.get("ANTHROPIC_API_KEY","")
    if not key or not key.startswith("sk-"):
        print("❌ 未找到有效的 ANTHROPIC_API_KEY，请检查 .env 文件")
        sys.exit(1)
    print(f"✅ API Key 已加载（前12位：{key[:12]}...）")


# ── 界面 ──────────────────────────────────────────────────
def build_app():
    has_key    = bool(os.environ.get("ANTHROPIC_API_KEY","").strip())
    mode_label = "🟡 演示模式" if not has_key else "🟢 完整模式"

    with gr.Blocks(title="FBAR 华助扫描器") as app:
        state = gr.State({})

        gr.Markdown(f"""# 🏦 FBAR 华助扫描器
**斌哥北美养老财务笔记 · FinDocIP** &nbsp;|&nbsp; {mode_label}

帮助在美华人完成 FBAR（FinCEN Form 114）合规自查，全程中文。

> ⚠️ 本工具仅供教育参考，不构成法律或税务建议。""")

        with gr.Tabs():

            with gr.Tab("① 余额快算 & 资格判断"):
                gr.Markdown("输入所有海外账户余额的合计峰值（年内任意一天最高），自动换算并判断是否需要申报。")
                with gr.Row():
                    with gr.Column():
                        identity = gr.Radio(label="美国税务身份", choices=["公民 / 绿卡持有者","H-1B / L-1 / O-1（通过实质居留测试）","F-1 / OPT（前5年豁免）","非居民（刚登陆，天数未到）"], value="公民 / 绿卡持有者")
                        cny_input = gr.Number(label="海外账户年内最高余额合计（人民币元）", value=103100, minimum=0)
                        calc_btn = gr.Button("计算 & 判断", variant="primary", size="lg")
                    with gr.Column():
                        usd_output  = gr.Markdown("**填写左侧后点击计算**")
                        verdict_out = gr.Markdown()
                calc_btn.click(step1_check, [identity, cny_input], [usd_output, verdict_out])
                gr.Markdown("---\n**汇率**：FinCEN 2024年末官方汇率 CNY/USD = **7.1786**")

            with gr.Tab("② 文档扫描（AI OCR）"):
                gr.Markdown("上传中国银行对账单 PDF 或截图，AI 自动识别账户名、余额，换算为美元。\n\n**支持**：PDF · PNG · JPG | 招商 · 工行 · 建行 · 支付宝")
                with gr.Row():
                    with gr.Column():
                        file_input = gr.File(label="上传对账单", file_types=[".pdf",".png",".jpg",".jpeg"])
                        scan_btn   = gr.Button("开始扫描", variant="primary", size="lg")
                    with gr.Column():
                        scan_output = gr.Markdown("上传文件后点击扫描")
                scan_table = gr.DataFrame(label="识别到的账户", interactive=False)
                scan_btn.click(process_uploaded_file, [file_input, state], [scan_output, scan_table, state])

            with gr.Tab("③ 完整评估"):
                gr.Markdown("基于扫描结果生成完整 FBAR 申报义务评估报告。请先完成「文档扫描」或「余额快算」。")
                eval_btn    = gr.Button("生成评估报告", variant="primary", size="lg")
                eval_output = gr.Markdown()
                gr.HTML("""
                <button onclick="window.print()" style="
                    width:100%; padding:12px; margin-top:8px;
                    background:#444; color:white; font-size:15px;
                    border:none; border-radius:6px; cursor:pointer;">
                    📄 打印 / 另存为 PDF
                </button>
                """)
                eval_btn.click(run_full_evaluation, [state], [eval_output, state])

            with gr.Tab("④ 智能问答"):
                gr.Markdown("用中文提问任何 FBAR 相关问题")
                chatbot    = gr.Chatbot(height=400, label="FBAR 助手")
                with gr.Row():
                    chat_input = gr.Textbox(placeholder="例如：支付宝余额宝需要申报吗？", label="", scale=4)
                    send_btn   = gr.Button("发送", variant="primary", scale=1)
                with gr.Row():
                    for q in ["申报截止日期","漏报怎么补救","支付宝算吗","配偶账户"]:
                        gr.Button(q, size="sm").click(fn=lambda x=q: x, outputs=chat_input)
                send_btn.click(chat_with_agent, [chat_input, chatbot, state], [chatbot, state]).then(lambda: "", outputs=chat_input)
                chat_input.submit(chat_with_agent, [chat_input, chatbot, state], [chatbot, state]).then(lambda: "", outputs=chat_input)

        gr.Markdown("---\n⚖️ 本工具仅供教育参考，不构成专业税务或法律建议。复杂情况请咨询持牌 CPA 或 Enrolled Agent。\n\n**斌哥北美养老财务笔记** · FinDocIP · 小红书 @FinDocIP")

    return app


# ── 入口 ─────────────────────────────────────────────────
def main():
    parser = argparse.ArgumentParser(description="FBAR 华助扫描器")
    parser.add_argument("--port",     type=int, default=7860)
    parser.add_argument("--share",    action="store_true")
    parser.add_argument("--no-check", action="store_true")
    args = parser.parse_args()
    if not args.no_check:
        check_environment()
    print("🚀 正在启动 FBAR 华助扫描器...")
    build_app().launch(server_name="0.0.0.0", server_port=args.port, share=args.share, show_error=True, quiet=False)

if __name__ == "__main__":
    main()
