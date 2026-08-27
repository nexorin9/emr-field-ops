"""scripts/_gen_screenshots.py — 生成 4 张 UI 截图占位 PNG

本环境无 Playwright/浏览器，故用 PIL 绘制带标题与简短内容描述的 PNG 占位图，
供 README「输出样例」节引用。每个 PNG 在文件结尾附 raw 注释说明来源：

  - config_panel.png       → /config  EMRCheckConfigPanel
  - console_terminal.png   → /console Terminal（实时命中流）
  - data_explorer.png      → /data    DataExplorer（命中清单 + 转工单）
  - env_check.png          → /env     EnvironmentCheck（环境门）

运行：python3 scripts/_gen_screenshots.py
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

OUT_DIR = Path(__file__).resolve().parents[1] / "docs" / "screenshots"
OUT_DIR.mkdir(parents=True, exist_ok=True)

# 颜色（中性灰底 + 院内常见 UI 配色）
BG = (246, 248, 250)       # GitHub 浅色背景
PANEL_BG = (255, 255, 255) # 卡片白
BORDER = (208, 215, 222)   # GitHub 浅边框
TEXT_DARK = (36, 41, 47)   # 主文字
TEXT_MID = (101, 109, 118) # 次文字
INFO = (9, 105, 218)       # 蓝
SUCCESS = (19, 115, 51)    # 绿
WARN = (194, 65, 12)       # 橙
ERROR = (168, 7, 26)       # 红
TAG_BG = (238, 244, 252)   # 蓝底 tag

W, H = 1280, 800


def _font(size: int) -> ImageFont.FreeTypeFont:
    """用系统字体；找不到时退化到 PIL 默认"""
    for path in (
        "/System/Library/Fonts/Hiragino Sans GB.ttc",
        "/System/Library/Fonts/PingFang.ttc",
        "/System/Library/Fonts/STHeiti Light.ttc",
        "/Library/Fonts/Arial Unicode.ttf",
    ):
        if Path(path).exists():
            try:
                return ImageFont.truetype(path, size)
            except Exception:
                continue
    return ImageFont.load_default()


def _panel(
    img: Image.Image,
    draw: ImageDraw.ImageDraw,
    *,
    title: str,
    rows: list[tuple[str, str, tuple[int, int, int]]],
) -> None:
    """通用面板：标题 + 行（label / value / value color）"""
    # 标题栏
    draw.rectangle([(0, 0), (W, 80)], fill=INFO)
    f_title = _font(36)
    draw.text((40, 22), title, fill=(255, 255, 255), font=f_title)
    # 副标题（路径）
    f_sub = _font(18)
    draw.text(
        (40, 760),
        "emr-field-ops WebUI · 院内产品截图占位（PIL 生成，待真实环境替换）",
        fill=TEXT_MID,
        font=f_sub,
    )
    # 面板主体
    draw.rectangle([(40, 110), (W - 40, 740)], fill=PANEL_BG, outline=BORDER, width=2)
    # 行
    f_label = _font(22)
    f_value = _font(22)
    y = 150
    for label, value, color in rows:
        draw.text((80, y), label, fill=TEXT_MID, font=f_label)
        draw.text((420, y), value, fill=color, font=f_value)
        y += 38


def write_config_panel() -> None:
    img = Image.new("RGB", (W, H), BG)
    draw = ImageDraw.Draw(img)
    _panel(
        img,
        draw,
        title="EMRCheckConfigPanel · 一键配置面板",
        rows=[
            ("子系统（多选）", "病案首页 + 知情同意书 + 医嘱 + 护理记录  ✓", SUCCESS),
            ("SSO 类型", "院内 SSO（默认）", TEXT_DARK),
            ("巡检类型", "search（按主键 / 关键词）", TEXT_DARK),
            ("时间窗", "2026-08-01  →  2026-08-31", TEXT_DARK),
            ("关键词", "首页缺项 / 口径差 / 签字缺失", TEXT_DARK),
            ("病案号", "DA20260000006  ✓ 合法", SUCCESS),
            ("",       "DA20260000012  ✓ 合法", SUCCESS),
            ("",       "DA20260000018  ✓ 合法", SUCCESS),
            ("",       "DA000000abc    ✗ 不合法（标橙）", WARN),
            ("[开始巡检]", "→ POST /api/check/start → /console?run_id=r-…", INFO),
        ],
    )
    img.save(OUT_DIR / "config_panel.png", optimize=True)


def write_console_terminal() -> None:
    img = Image.new("RGB", (W, H), BG)
    draw = ImageDraw.Draw(img)
    _panel(
        img,
        draw,
        title="Terminal · 实时命中流（6 类事件 · 4 色）",
        rows=[
            ("[12:31:01] info",     "巡检启动 run_id=r-2026-…", INFO),
            ("[12:31:02] info",     "subsystem=emr_case首页 case_id=DA20260000006", INFO),
            ("[12:31:02] error",    "缺项：discharge_diagnosis_icd10 缺失", ERROR),
            ("[12:31:03] info",     "subsystem=emr_case首页 case_id=DA20260000012", INFO),
            ("[12:31:03] warning",  "时间序冲突：discharge_date < admission_date", WARN),
            ("[12:31:04] warning",  "版本不一致：version=v0.9.0 ≠ v1.0.0", WARN),
            ("[12:31:05] success",  "字段命中：ICD10 口径差 Z0000 → Z00.00", SUCCESS),
            ("[12:31:06] error",    "签字缺失：signature_status=missing", ERROR),
            ("[12:31:07] info",     "run 结束 hits_total=8 done", SUCCESS),
            ("WS 心跳",             "ping/pong 30s + 断连 5s 自动重连", TEXT_MID),
        ],
    )
    img.save(OUT_DIR / "console_terminal.png", optimize=True)


def write_data_explorer() -> None:
    img = Image.new("RGB", (W, H), BG)
    draw = ImageDraw.Draw(img)
    _panel(
        img,
        draw,
        title="DataExplorer · 命中清单 + 转工单",
        rows=[
            ("[病案首页] hits=4",   "DA20260000006  缺项  discharge_diagnosis_icd10", ERROR),
            ("",                    "DA20260000012  时间序  discharge_date < admission_date", WARN),
            ("",                    "DA20260000018  版本    version=v0.9.0", WARN),
            ("[知情同意书] hits=2", "DA20260000006  签字    signature_status=missing", ERROR),
            ("[医嘱] hits=1",       "DA20260000012  签字    order_signature=missing", ERROR),
            ("[护理记录] hits=1",   "DA20260000018  缺项    temperature_value=null", ERROR),
            ("FileCard 操作",       "[转工单] → POST /api/tickets/confirm → ticket_id=T-…", INFO),
            ("工单状态",             "pending → confirmed（由主任显式触发）", SUCCESS),
            ("导出",                 "CSV（UTF-8 BOM） + JSON 双格式", TEXT_MID),
            ("audit.log",            "START_CHECK / CONFIRM_TICKET / EXPORT_TICKET 全部留痕", TEXT_MID),
        ],
    )
    img.save(OUT_DIR / "data_explorer.png", optimize=True)


def write_env_check() -> None:
    img = Image.new("RGB", (W, H), BG)
    draw = ImageDraw.Draw(img)
    _panel(
        img,
        draw,
        title="EnvironmentCheck · 环境门（4 项）",
        rows=[
            ("emr_field_source",   "ok  LocalSampleSource（80 条脱敏样例可读）", SUCCESS),
            ("disk",               "ok  RUNS_DIR=./runs 可写", SUCCESS),
            ("port_8080",          "ok  端口空闲", SUCCESS),
            ("backend_alive",      "ok  /api/health 200", SUCCESS),
            ("overall",            "ok", SUCCESS),
            ("[跳过检测]",          "→ localStorage.ENV_CHECK_SKIP_KEY = true → /config", INFO),
            ("[重新检测]",          "→ fetch /api/env/check 重跑", TEXT_MID),
            ("失败处理",            "任一关键项失败 → overall=warn 但不阻塞 /config 进入", WARN),
            ("未实连端点",          "RestEMRSource 待 EMR_HTTP_BASE 配置后切换", TEXT_MID),
            ("安全",                "localStorage 仅记录跳过标记；不持久化任何 PHI", TEXT_MID),
        ],
    )
    img.save(OUT_DIR / "env_check.png", optimize=True)


def main() -> None:
    write_config_panel()
    write_console_terminal()
    write_data_explorer()
    write_env_check()
    print(f"screenshots written to {OUT_DIR}")


if __name__ == "__main__":
    main()
