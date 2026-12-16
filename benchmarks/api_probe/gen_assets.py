import io
import json
import os
import subprocess
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

ASSETS_DIR = Path("benchmarks/api_probe/assets")
ASSETS_DIR.mkdir(parents=True, exist_ok=True)


def load_font(size: int):
    candidates = [
        r"C:\Windows\Fonts\msyh.ttc",
        r"C:\Windows\Fonts\msyhbd.ttc",
        r"C:\Windows\Fonts\simhei.ttf",
        r"C:\Windows\Fonts\segoeui.ttf",
        r"C:\Windows\Fonts\arial.ttf",
    ]
    for p in candidates:
        if os.path.exists(p):
            try:
                return ImageFont.truetype(p, size)
            except Exception:
                pass
    return ImageFont.load_default()


def make_desktop_ui(step: int = 0, timestamp_label: str | None = None, width: int = 1920, height: int = 1080) -> tuple[Image.Image, dict]:
    """
    Generate a crisp, realistic 1920x1080 Windows desktop + browser + app screenshot
    with ground-truth UI target bounding boxes (normalized 0..1000 and pixel coords).
    step controls dynamic state so multi-frame collages & delta frames show real UI changes.
    """
    img = Image.new("RGB", (width, height), (28, 34, 48))
    draw = ImageDraw.Draw(img)

    sx = width / 1920.0
    sy = height / 1080.0

    def r(x1, y1, x2, y2):
        return (int(x1 * sx), int(y1 * sy), int(x2 * sx), int(y2 * sy))

    def pt(x, y):
        return (int(x * sx), int(y * sy))

    f_lg = load_font(max(12, int(24 * sy)))
    f_md = load_font(max(10, int(18 * sy)))
    f_sm = load_font(max(9, int(14 * sy)))
    f_xs = load_font(max(8, int(12 * sy)))

    # Wallpaper gradient-ish blocks
    draw.rectangle(r(0, 0, 1920, 1032), fill=(24, 34, 54))
    draw.rectangle(r(0, 1032, 1920, 1080), fill=(18, 22, 30))  # Taskbar

    # Desktop icons on left
    icons = [
        ("此电脑", 36, 40),
        ("回收站", 36, 140),
        ("Chrome", 36, 240),
        ("VS Code", 36, 340),
        ("微信", 36, 440),
    ]
    targets = {}
    for name, ix, iy in icons:
        box = r(ix, iy, ix + 64, iy + 64)
        draw.rounded_rectangle(box, radius=max(2, int(8 * sy)), fill=(62, 110, 190), outline=(140, 180, 240))
        draw.text(pt(ix + 6, iy + 68), name, fill=(235, 240, 250), font=f_xs)
        targets[f"icon_{name}"] = {
            "px": [int((ix + 32) * sx), int((iy + 32) * sy)],
            "norm": [round((ix + 32) / 1920 * 1000), round((iy + 32) / 1080 * 1000)],
        }

    # Main Browser Window
    win = r(180, 70, 1740, 980)
    draw.rounded_rectangle(win, radius=max(4, int(10 * sy)), fill=(248, 249, 252), outline=(90, 100, 120), width=2)
    # Title bar / tabs
    draw.rectangle(r(180, 70, 1740, 114), fill=(226, 232, 242))
    draw.rounded_rectangle(r(196, 78, 430, 114), radius=max(3, int(6 * sy)), fill=(255, 255, 255))
    tab_title = ["新标签页 - Chrome", "天气搜索 - Chrome", "上海天气详情 - Chrome", "设置面板 - Chrome"][step % 4]
    draw.text(pt(210, 86), tab_title, fill=(30, 35, 45), font=f_sm)

    # Window controls (min/max/close)
    draw.rectangle(r(1690, 72, 1738, 112), fill=(220, 68, 68))
    draw.text(pt(1708, 80), "X", fill=(255, 255, 255), font=f_md)
    targets["win_close"] = {"px": [int(1714 * sx), int(92 * sy)], "norm": [893, 85]}

    # Address bar
    draw.rectangle(r(180, 114, 1740, 162), fill=(242, 244, 248))
    draw.rounded_rectangle(r(310, 122, 1500, 154), radius=max(4, int(14 * sy)), fill=(255, 255, 255), outline=(180, 190, 210))
    urls = [
        "https://www.baidu.com",
        "https://www.baidu.com/s?wd=今天天气",
        "https://weather.cma.cn/shanghai",
        "https://settings.local/display",
    ]
    draw.text(pt(330, 129), urls[step % 4], fill=(40, 45, 55), font=f_sm)
    targets["address_bar"] = {"px": [int(905 * sx), int(138 * sy)], "norm": [471, 128]}

    # Page content varies by step
    if step % 4 == 0:
        draw.text(pt(790, 260), "百度一下  Baidu Search", fill=(36, 95, 220), font=f_lg)
        # Search input box
        draw.rounded_rectangle(r(520, 340, 1260, 404), radius=max(3, int(8 * sy)), fill=(255, 255, 255), outline=(65, 115, 235), width=2)
        draw.text(pt(540, 360), "请输入搜索关键词...", fill=(150, 155, 165), font=f_md)
        targets["search_input"] = {"px": [int(890 * sx), int(372 * sy)], "norm": [464, 344]}
        # Search button
        draw.rounded_rectangle(r(1270, 340, 1410, 404), radius=max(3, int(8 * sy)), fill=(48, 105, 238))
        draw.text(pt(1300, 358), "百度一下", fill=(255, 255, 255), font=f_md)
        targets["search_button"] = {"px": [int(1340 * sx), int(372 * sy)], "norm": [698, 344]}

        # Quick links + small dense text to test OCR legibility
        links = [
            ("今日热点: 12月15日 上海 晴 14°C / 6°C", 520, 460),
            ("订单编号: DS-2026-94821 | 状态: 已发货", 520, 500),
            ("会议提醒: 15:30 产品评审会 (会议室 B-304)", 520, 540),
            ("快捷操作: [导出报表]  [刷新缓存]  [系统设置]", 520, 580),
        ]
        for txt, lx, ly in links:
            draw.text(pt(lx, ly), txt, fill=(45, 52, 66), font=f_sm)

        # Action button bottom right
        draw.rounded_rectangle(r(1480, 860, 1680, 916), radius=max(3, int(8 * sy)), fill=(34, 158, 92))
        draw.text(pt(1522, 876), "确认提交", fill=(255, 255, 255), font=f_md)
        targets["confirm_button"] = {"px": [int(1580 * sx), int(888 * sy)], "norm": [823, 822]}
    elif step % 4 == 1:
        draw.rounded_rectangle(r(240, 190, 980, 240), radius=6, fill=(255, 255, 255), outline=(65, 115, 235), width=2)
        draw.text(pt(260, 204), "今天的天气", fill=(20, 20, 20), font=f_md)
        draw.rounded_rectangle(r(1000, 190, 1120, 240), radius=6, fill=(48, 105, 238))
        draw.text(pt(1035, 204), "搜索", fill=(255, 255, 255), font=f_md)
        # Weather card
        draw.rounded_rectangle(r(240, 270, 1120, 520), radius=10, fill=(235, 244, 255), outline=(140, 180, 235), width=2)
        draw.text(pt(270, 295), "上海 · 今天天气: 晴转多云  14°C", fill=(25, 50, 110), font=f_lg)
        draw.text(pt(270, 350), "空气质量: 优 (AQI 32) | 东北风 3级 | 湿度 48%", fill=(45, 65, 95), font=f_md)
        draw.text(pt(270, 400), "明日预报: 多云 15°C / 7°C | 紫外线: 中等", fill=(45, 65, 95), font=f_sm)
        draw.rounded_rectangle(r(270, 450, 470, 496), radius=6, fill=(48, 105, 238))
        draw.text(pt(300, 462), "查看未来7天", fill=(255, 255, 255), font=f_sm)
        targets["7day_button"] = {"px": [int(370 * sx), int(473 * sy)], "norm": [193, 438]}
    elif step % 4 == 2:
        draw.text(pt(260, 200), "未来7天天气预报 - 上海", fill=(25, 50, 110), font=f_lg)
        days = ["周二 14/6°C 晴", "周三 15/7°C 多云", "周四 12/5°C 小雨", "周五 10/3°C 阴", "周六 11/4°C 晴"]
        for idx, d in enumerate(days):
            bx = 260 + idx * 280
            draw.rounded_rectangle(r(bx, 270, bx + 250, 470), radius=8, fill=(240, 246, 255), outline=(160, 185, 225))
            draw.text(pt(bx + 20, 310), d, fill=(30, 40, 60), font=f_sm)
        draw.rounded_rectangle(r(260, 520, 480, 570), radius=6, fill=(220, 120, 30))
        draw.text(pt(295, 534), "复制天气摘要", fill=(255, 255, 255), font=f_md)
        targets["copy_weather_button"] = {"px": [int(370 * sx), int(545 * sy)], "norm": [193, 505]}
    else:
        draw.text(pt(260, 200), "系统设置 · 显示与通知", fill=(30, 35, 50), font=f_lg)
        draw.rounded_rectangle(r(260, 280, 640, 340), radius=6, fill=(235, 238, 245))
        draw.text(pt(280, 300), "深色模式: [关闭]  缩放: 125%", fill=(30, 35, 50), font=f_md)
        draw.rounded_rectangle(r(260, 380, 440, 435), radius=6, fill=(34, 158, 92))
        draw.text(pt(300, 396), "保存设置", fill=(255, 255, 255), font=f_md)
        targets["save_settings"] = {"px": [int(350 * sx), int(407 * sy)], "norm": [182, 377]}

    # Taskbar items + clock
    draw.rounded_rectangle(r(680, 1038, 730, 1074), radius=4, fill=(48, 120, 240))
    draw.text(pt(692, 1046), "Win", fill=(255, 255, 255), font=f_xs)
    clock_str = f"14:2{step % 10}:0{(step * 7) % 10}"
    draw.text(pt(1815, 1046), clock_str, fill=(235, 240, 248), font=f_sm)

    # Optional timestamp watermark (like timed collage frame)
    if timestamp_label:
        draw.rectangle(r(0, 0, 260, 42), fill=(0, 0, 0))
        draw.text(pt(10, 8), timestamp_label, fill=(255, 230, 80), font=f_md)

    return img, targets


def make_collage_3x3(frames: list[Image.Image], total_w: int, total_h: int) -> Image.Image:
    """Stitch up to 9 frames into a 3x3 grid of exact size (total_w, total_h)."""
    canvas = Image.new("RGB", (total_w, total_h), (12, 14, 18))
    cell_w = total_w // 3
    cell_h = total_h // 3
    draw = ImageDraw.Draw(canvas)
    f_tag = load_font(max(12, int(cell_h * 0.08)))
    for i, fr in enumerate(frames[:9]):
        r_idx, c_idx = divmod(i, 3)
        resized = fr.resize((cell_w, cell_h), Image.Resampling.LANCZOS)
        x0, y0 = c_idx * cell_w, r_idx * cell_h
        canvas.paste(resized, (x0, y0))
        # Red border & frame index + timestamp tag
        draw.rectangle((x0, y0, x0 + cell_w - 1, y0 + cell_h - 1), outline=(220, 70, 70), width=2)
        tag = f"F{i+1} t+{i*0.8:.1f}s"
        draw.rectangle((x0 + 2, y0 + 2, x0 + int(cell_w * 0.38), y0 + int(cell_h * 0.13)), fill=(0, 0, 0))
        draw.text((x0 + 6, y0 + 4), tag, fill=(255, 235, 60), font=f_tag)
    return canvas


def generate_all():
    # Generate base frames
    base_frames = []
    gt = {}
    for step in range(9):
        img, targets = make_desktop_ui(step=step, timestamp_label=f"t+{step*0.8:.1f}s")
        base_frames.append(img)
        if step < 4:
            gt[f"step_{step}"] = targets
            img.save(ASSETS_DIR / f"desktop_step{step}_1920x1080.png")

    # Save 3x3 collages at 1920x1080, 1536x864, 1280x720
    for cw, ch in [(1920, 1080), (1536, 864), (1280, 720)]:
        col = make_collage_3x3(base_frames, cw, ch)
        col.save(ASSETS_DIR / f"collage_3x3_{cw}x{ch}.jpg", quality=75)

    # Also capture a real Windows desktop screenshot via PowerShell (if possible) for realism comparison
    ps_capture = r"""
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
$bounds = [System.Windows.Forms.Screen]::PrimaryScreen.Bounds
$bmp = New-Object System.Drawing.Bitmap $bounds.Width, $bounds.Height
$g = [System.Drawing.Graphics]::FromImage($bmp)
$g.CopyFromScreen($bounds.Location, [System.Drawing.Point]::Empty, $bounds.Size)
$bmp.Save('benchmarks/api_probe/assets/real_desktop.png', [System.Drawing.Imaging.ImageFormat]::Png)
$g.Dispose(); $bmp.Dispose()
Write-Output "$($bounds.Width)x$($bounds.Height)"
"""
    res = subprocess.run(["powershell", "-NoProfile", "-Command", ps_capture], capture_output=True, text=True)
    print("Real desktop capture:", res.returncode, res.stdout.strip(), res.stderr.strip())

    with open(ASSETS_DIR / "ground_truth.json", "w", encoding="utf-8") as f:
        json.dump(gt, f, ensure_ascii=False, indent=2)
    print("Generated visual assets in", ASSETS_DIR)


if __name__ == "__main__":
    generate_all()
