"""
pdf_export.py
PDF 数据包生成 — 付费功能核心

生成 CPA-ready 的 FBAR 准备包，包含：
- 申报人基本信息摘要
- 所有账户明细（英文字段，对应 FinCEN 114）
- 缺失字段清单
- 操作步骤指引

依赖: pip install reportlab
"""

import io
from dataclasses import dataclass
from datetime import datetime
from typing import Optional

from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import inch
from reportlab.platypus import (
    HRFlowable, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle,
)


@dataclass
class UserProfile:
    """申报人信息（不存储 SSN，提示用户自填）"""
    name_en:      str = ""       # 英文姓名（与护照一致）
    address:      str = ""       # 美国地址
    tax_year:     int = 2024
    filing_date:  str = ""


def generate_fbar_pdf(
    accounts: list[dict],
    verdict: dict,
    user: Optional[UserProfile] = None,
    watermark: str = "",         # "DRAFT" 或 "" 正式版
) -> bytes:
    """
    生成 FBAR 数据准备包 PDF
    
    Returns: PDF 字节流
    """
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=letter,
        rightMargin=0.75 * inch,
        leftMargin=0.75 * inch,
        topMargin=0.75 * inch,
        bottomMargin=0.75 * inch,
    )

    styles = getSampleStyleSheet()
    story  = []

    # 定义样式
    title_style = ParagraphStyle(
        "title",
        parent=styles["Title"],
        fontSize=18,
        spaceAfter=6,
        textColor=colors.HexColor("#1a1a2e"),
    )
    h2_style = ParagraphStyle(
        "h2",
        parent=styles["Heading2"],
        fontSize=13,
        spaceBefore=14,
        spaceAfter=6,
        textColor=colors.HexColor("#185fa5"),
        borderPad=4,
    )
    body_style = ParagraphStyle(
        "body",
        parent=styles["Normal"],
        fontSize=10,
        spaceAfter=4,
        leading=14,
    )
    warning_style = ParagraphStyle(
        "warning",
        parent=styles["Normal"],
        fontSize=9,
        textColor=colors.HexColor("#854f0b"),
        backColor=colors.HexColor("#faeeda"),
        borderPad=6,
        leftIndent=8,
        rightIndent=8,
    )
    disclaimer_style = ParagraphStyle(
        "disclaimer",
        parent=styles["Normal"],
        fontSize=8,
        textColor=colors.grey,
        spaceAfter=4,
    )

    # ── 封面头部 ──
    story.append(Paragraph("FBAR 华助扫描器", title_style))
    story.append(Paragraph(
        f"FinCEN Form 114 — 数据准备包  |  {datetime.now().strftime('%Y年%m月%d日')}",
        body_style
    ))
    if watermark == "DRAFT":
        story.append(Paragraph(
            "⚠️ 草稿版本 — 请核对所有信息后再提交申报",
            warning_style
        ))
    story.append(HRFlowable(width="100%", thickness=1, color=colors.HexColor("#185fa5")))
    story.append(Spacer(1, 0.15 * inch))

    # ── 申报结论摘要 ──
    story.append(Paragraph("申报义务判断结论", h2_style))
    verdict_color = {
        "required":     "#a32d2d",
        "not_required": "#3b6d11",
        "borderline":   "#854f0b",
        "exempt":       "#3b6d11",
    }.get(verdict.get("verdict", ""), "#1a1a2e")

    verdict_label = {
        "required":     "需要申报",
        "not_required": "无需申报",
        "borderline":   "接近门槛，需进一步确认",
        "exempt":       "身份豁免，无需申报",
    }.get(verdict.get("verdict", ""), "未知")

    summary_data = [
        ["判断结论",    verdict_label],
        ["账户合计余额（USD）", f"${verdict.get('total_usd', 0):,.2f}"],
        ["申报截止日期",  verdict.get("filing_deadline", "2025-10-15")],
        ["税年",         str(verdict.get("tax_year", 2024))],
    ]

    summary_table = Table(summary_data, colWidths=[2.2 * inch, 4.5 * inch])
    summary_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#e6f1fb")),
        ("TEXTCOLOR",  (0, 0), (0, -1), colors.HexColor("#0c447c")),
        ("FONTNAME",   (0, 0), (0, -1), "Helvetica-Bold"),
        ("FONTSIZE",   (0, 0), (-1, -1), 10),
        ("ROWBACKGROUNDS", (0, 0), (-1, -1), [colors.white, colors.HexColor("#f8f8f8")]),
        ("GRID",       (0, 0), (-1, -1), 0.5, colors.HexColor("#d0d0d0")),
        ("PADDING",    (0, 0), (-1, -1), 6),
    ]))
    story.append(summary_table)
    story.append(Spacer(1, 0.15 * inch))

    # ── 警告事项 ──
    if verdict.get("warnings"):
        story.append(Paragraph("注意事项", h2_style))
        for warn in verdict["warnings"]:
            story.append(Paragraph(f"• {warn}", warning_style))
            story.append(Spacer(1, 0.05 * inch))

    # ── 账户明细表 ──
    story.append(Paragraph("账户明细（FinCEN 114 字段）", h2_style))
    story.append(Paragraph(
        "以下信息对应 FinCEN Form 114 各字段，请在 BSA E-Filing 系统中逐账户填写。",
        body_style
    ))
    story.append(Spacer(1, 0.1 * inch))

    # 表头
    acct_header = [
        "金融机构名称\n(英文)", "账户类型", "最高余额\n(USD)", "开户国", "账号尾4位", "支行地址"
    ]
    acct_rows = [acct_header]

    type_labels = {
        "bank":           "Bank Account",
        "securities":     "Securities Account",
        "mutual_fund":    "Other Financial\n(Mutual Fund)",
        "insurance":      "Insurance\n(Cash Value)",
        "digital_wallet": "Other Financial\n(Digital Wallet)",
    }

    for acct in accounts:
        acct_rows.append([
            acct.get("institution_en", ""),
            type_labels.get(acct.get("account_type", "bank"), "Other"),
            f"${acct.get('max_balance_usd', 0):,.2f}",
            acct.get("country", "CN"),
            acct.get("last4", "****"),
            acct.get("branch_address", "【需补充】"),
        ])

    # 合计行
    total_usd = sum(a.get("max_balance_usd", 0) for a in accounts)
    acct_rows.append(["合计", "", f"${total_usd:,.2f}", "", "", ""])

    acct_table = Table(
        acct_rows,
        colWidths=[2.0*inch, 1.1*inch, 0.9*inch, 0.6*inch, 0.8*inch, 1.3*inch],
    )
    acct_table.setStyle(TableStyle([
        # 表头行
        ("BACKGROUND",  (0, 0), (-1, 0), colors.HexColor("#185fa5")),
        ("TEXTCOLOR",   (0, 0), (-1, 0), colors.white),
        ("FONTNAME",    (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTSIZE",    (0, 0), (-1, -1), 9),
        ("ALIGN",       (2, 0), (2, -1), "RIGHT"),  # 金额右对齐
        ("ROWBACKGROUNDS", (0, 1), (-1, -2), [colors.white, colors.HexColor("#f0f4f8")]),
        # 合计行
        ("BACKGROUND",  (0, -1), (-1, -1), colors.HexColor("#e6f1fb")),
        ("FONTNAME",    (0, -1), (-1, -1), "Helvetica-Bold"),
        ("TEXTCOLOR",   (2, -1), (2, -1), colors.HexColor("#a32d2d")),
        # 边框
        ("GRID",        (0, 0), (-1, -1), 0.5, colors.HexColor("#c0c0c0")),
        ("PADDING",     (0, 0), (-1, -1), 5),
        ("VALIGN",      (0, 0), (-1, -1), "MIDDLE"),
    ]))
    story.append(acct_table)
    story.append(Spacer(1, 0.15 * inch))

    # ── 缺失字段清单 ──
    missing_fields = [a for a in accounts if not a.get("branch_address") or not a.get("full_account_no")]
    if missing_fields:
        story.append(Paragraph("待补充信息", h2_style))
        story.append(Paragraph(
            "以下字段在 FinCEN 114 中为必填项，请在提交前补充完整：",
            body_style
        ))
        for acct in missing_fields:
            items = []
            if not acct.get("branch_address"):
                items.append("支行英文地址")
            if not acct.get("full_account_no"):
                items.append("完整账号（非尾号）")
            story.append(Paragraph(
                f"• {acct.get('institution_cn', '未知机构')} — 缺少：{', '.join(items)}",
                body_style
            ))

    # ── 操作步骤 ──
    story.append(Paragraph("申报步骤参考", h2_style))
    steps = [
        "登录 BSA E-Filing 系统: bsaefiling.fincen.treas.gov",
        "选择 'File FinCEN Form 114'，注册账户（免费）",
        "填写申报人信息（姓名与护照/SSN一致）",
        "按上表逐一添加账户信息，注意使用完整账号",
        "电子签名并提交，保存系统生成的确认号",
        f"截止日期：{verdict.get('filing_deadline', '2025-10-15')}",
    ]
    for i, step in enumerate(steps, 1):
        story.append(Paragraph(f"{i}. {step}", body_style))

    # ── 免责声明 ──
    story.append(Spacer(1, 0.2 * inch))
    story.append(HRFlowable(width="100%", thickness=0.5, color=colors.grey))
    story.append(Spacer(1, 0.05 * inch))
    story.append(Paragraph(
        "免责声明：本报告由 FBAR 华助扫描器（斌哥北美养老财务笔记 · FinDocIP）自动生成，"
        "仅供参考，不构成专业税务或法律建议。复杂情况请咨询持牌 CPA 或 Enrolled Agent。"
        "申报人对最终提交的申报内容负全部责任。",
        disclaimer_style
    ))

    doc.build(story)
    return buffer.getvalue()


if __name__ == "__main__":
    # 测试生成
    test_accounts = [
        {
            "institution_cn": "招商银行",
            "institution_en": "China Merchants Bank",
            "account_type":   "bank",
            "max_balance_usd": 7299.0,
            "country":        "CN",
            "last4":          "6821",
            "branch_address": None,
        },
        {
            "institution_cn": "余额宝",
            "institution_en": "Yu'e Bao (Ant Group)",
            "account_type":   "mutual_fund",
            "max_balance_usd": 1755.0,
            "country":        "CN",
            "last4":          "",
            "branch_address": "Ant Group, 556 Xixi Road, Hangzhou, China",
        },
    ]
    test_verdict = {
        "verdict":         "required",
        "total_usd":       9054.0,
        "filing_deadline": "2025-10-15",
        "tax_year":        2024,
        "warnings":        ["余额宝可能同时触发 PFIC 申报，建议咨询 CPA。"],
    }

    pdf_bytes = generate_fbar_pdf(test_accounts, test_verdict, watermark="DRAFT")
    output_path = "/mnt/user-data/outputs/fbar_data_package_sample.pdf"
    with open(output_path, "wb") as f:
        f.write(pdf_bytes)
    print(f"PDF 生成成功: {output_path}  ({len(pdf_bytes):,} bytes)")
