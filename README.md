# FBAR 华助扫描器 — 技术实现文档

## 项目结构

```
fbar_scanner/
├── core/
│   ├── fbar_rules.py        # FBAR 判断规则引擎
│   ├── ocr_agent.py         # Claude Vision OCR + 结构化提取
│   ├── fx_rates.py          # 汇率换算（FinCEN官方 + 实时API）
│   └── langchain_agent.py   # LangChain Agent 对话引擎
├── api/
│   └── main.py              # FastAPI 后端
├── ui/
│   └── gradio_app.py        # Gradio 前端（快速MVP）
├── export/
│   ├── pdf_export.py        # PDF数据包生成（付费功能）
│   └── excel_export.py      # Excel导出（付费功能）
├── tests/
│   └── test_core.py
├── requirements.txt
└── .env.example
```

## 快速启动

```bash
# 1. 克隆并安装依赖
pip install -r requirements.txt

# 2. 配置环境变量
cp .env.example .env
# 填入 ANTHROPIC_API_KEY

# 3. 启动 Gradio UI
python ui/gradio_app.py

# 4. 或启动 FastAPI 后端
uvicorn api.main:app --reload
```

## 关键设计决策

- OCR: Claude Vision（不需要安装PaddleOCR，中文识别更准）
- Agent: LangChain Tool Calling（判断逻辑 + OCR + 汇率三个工具）
- 前端: Gradio（1-2天出MVP）→ 后续迁移 Taro 小程序
- 汇率: FinCEN官方静态表（主） + exchangerate-api（备用）
