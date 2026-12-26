# MCP Computer Use

خادم MCP محلي يتيح لنموذج متصل رؤية الشاشة وتقريبها والتحكم بالفأرة ولوحة المفاتيح، مع OAuth 2.0 ونفق Cloudflare.

> **تحذير:** من يملك رمز الموافقة يملك تحكماً كاملاً بالجهاز. لا تشاركه، وأوقف الخادم بعد الانتهاء.

## التشغيل

يحتاج إلى Python 3.10+ و`cloudflared`.

```bash
python -m venv .venv
# Windows: .\.venv\Scripts\activate    |    macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
python mcp_tunnel_server.py
```

لقراءة نصوص الشاشة (اختياري) ثبّت Tesseract مع اللغة العربية.

## خيارات

- `--view-only`: دون أدوات الفأرة والكيبورد (لا يعطّل `run_command`)
- `--no-tunnel`: تشغيل محلي
- `--transport sse`: للعملاء الذين يحتاجون SSE

## الأمان

ادفع الفأرة إلى الزاوية العليا اليسرى لإيقاف أوامر الفأرة والكيبورد. خيار `--root` لا يقيّد أوامر الـ shell.

## المنصات

اختُبر على Linux (X11). لم يُختبر على Windows ولا macOS.

## الرخصة والحقوق

Copyright (c) 2026 mebdsn78-dev. منشور برخصة [MIT](LICENSE): الاستخدام والتعديل والتوزيع مسموح، بشرط إبقاء إشعار الحقوق.
