#!/usr/bin/env python3
"""카카오톡·OG 미리보기 이미지(1200×630)를 만든다.

    python3 tools/make_og.py

결과: static/leaders_og.png

※ 2026-12-15부터 실서버 카톡 카드는 대표님이 확정한 사진 카드 `static/leaders_og.jpg`
  (2048×1152, 원본 그대로)를 쓴다. OG 주소는 `templates/_og_meta.html` 한 곳에서 관리하니,
  이 스크립트로 PNG를 다시 만들어도 화면의 미리보기는 바뀌지 않는다(옛 PNG는 예비용).

리더스 CI(육각형 L)를 직접 그리고, 대표님 실제 명함(static/leaders_card.jpg)을
흰 테두리 안에 그대로 얹는다. 글씨는 저장소에 들어 있는 fonts/NanumGothic.ttf 로만
그리므로 어느 서버에서 다시 만들어도 두부(□)가 생기지 않는다.
"""

import os

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
APP_DIR = os.path.dirname(HERE)
STATIC = os.path.join(APP_DIR, "static")
FONT_PATH = os.path.join(APP_DIR, "fonts", "NanumGothic.ttf")

W, H = 1200, 630
NAVY = (46, 52, 70)        # #2E3446 리더스 차콜 네이비
DEEP = (25, 30, 44)        # #191E2C
GOLD = (200, 164, 93)      # #C8A45D 샴페인 골드
GOLD_SOFT = (227, 205, 155)
WHITE = (255, 255, 255)
MUTED = (176, 183, 199)


def font(size):
    return ImageFont.truetype(FONT_PATH, size)


def blend(a, b, t):
    return tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3))


def spaced(draw, xy, text, f, fill, gap=0.0, anchor_left=True):
    """letter-spacing 이 있는 글자 그리기(PIL 에는 기능이 없어 직접 벌린다)."""
    x, y = xy
    if gap:
        widths = [draw.textlength(ch, font=f) for ch in text]
        total = sum(widths) + gap * (len(text) - 1)
        if not anchor_left:
            x -= total
        for ch, w in zip(text, widths):
            draw.text((x, y), ch, font=f, fill=fill)
            x += w + gap
        return total
    draw.text((x, y), text, font=f, fill=fill)
    return draw.textlength(text, font=f)


def hexagon(cx, cy, r):
    """리더스 CI 육각형 꼭짓점(좌우가 뾰족하고 위아래가 평평)."""
    import math

    return [(cx + r * math.cos(math.radians(60 * k)),
             cy + r * math.sin(math.radians(60 * k))) for k in range(6)]


def logo_tile(r, color):
    """육각형 두 겹 + L 을 4배 크기로 그린 뒤 줄여(계단 없이) 돌려준다.

    선(line)으로 그리면 꼭짓점의 결합부가 둥개지거나 한쪽만 깎이므로, 꼭짓점을
    그대로 사는 "채운 도형 두 개의 차"로 테를 만든다.
    """
    s = 4                      # 슈퍼샘플링 배율
    size = int(round(r * 2.9))
    cx = cy = size * s / 2.0
    R = r * s

    def ring(outer_r, thick):
        m = Image.new("L", (size * s, size * s), 0)
        md = ImageDraw.Draw(m)
        md.polygon(hexagon(cx, cy, outer_r), fill=255)
        md.polygon(hexagon(cx, cy, outer_r - thick), fill=0)
        return m

    t1 = max(2.0, r * 0.115) * s
    m1, m2 = ring(R, t1), ring(R * 0.795, t1 * 0.42)
    mask = ImageChops.lighter(m1, m2)

    d = ImageDraw.Draw(mask)
    # L — 각진 채움 도형
    lw = R * 0.21
    x0, y0, y1, x1 = cx - R * 0.17, cy - R * 0.42, cy + R * 0.40, cx + R * 0.35
    d.polygon([(x0, y0), (x0 + lw, y0), (x0 + lw, y1 - lw),
               (x1, y1 - lw), (x1, y1), (x0, y1)], fill=255)

    tile = Image.new("RGBA", (size * s, size * s), color)
    tile.putalpha(mask)
    return tile.resize((size, size), Image.LANCZOS)


def draw_logo(img, cx, cy, r, color):
    tile = logo_tile(r, color)
    img.alpha_composite(tile, (int(round(cx - tile.width / 2)),
                               int(round(cy - tile.height / 2))))


def background():
    img = Image.new("RGB", (W, H), DEEP)
    d = ImageDraw.Draw(img)
    for y in range(H):
        t = y / (H - 1)
        d.line([(0, y), (W, y)], fill=blend(DEEP, NAVY, min(1.0, t * 1.15)))
    # 오른쪽 위 은은한 금빛
    glow = Image.new("L", (W, H), 0)
    gd = ImageDraw.Draw(glow)
    gd.ellipse([W - 620, -320, W + 260, 420], fill=70)
    glow = glow.filter(ImageFilter.GaussianBlur(140))
    img = Image.composite(Image.new("RGB", (W, H), blend(NAVY, GOLD, 0.30)), img, glow)
    return img


def paste_card(img):
    """대표님 명함 사진을 흰 테두리 + 그림자와 함께 오른쪽에 얹는다."""
    src_path = os.path.join(STATIC, "leaders_card.jpg")
    card = Image.open(src_path).convert("RGB")
    target_w = 438
    target_h = int(round(card.height * target_w / card.width))
    card = card.resize((target_w, target_h), Image.LANCZOS)

    x = W - 64 - target_w
    y = (H - target_h) // 2
    frame = 7
    box = (x - frame, y - frame, x + target_w + frame, y + target_h + frame)
    radius = 14

    # 그림자
    shadow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    sd = ImageDraw.Draw(shadow)
    sd.rounded_rectangle([box[0], box[1] + 16, box[2], box[3] + 16],
                         radius=radius, fill=(0, 0, 0, 150))
    shadow = shadow.filter(ImageFilter.GaussianBlur(22))
    img.paste(Image.alpha_composite(img.convert("RGBA"), shadow).convert("RGB"), (0, 0))

    # 흰 테두리
    d = ImageDraw.Draw(img)
    d.rounded_rectangle(box, radius=radius, fill=WHITE)

    # 모서리 둥글게 사진 얹기
    mask = Image.new("L", (target_w, target_h), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, target_w, target_h], radius=6, fill=255)
    img.paste(card, (x, y), mask)

    # 금빛 얇은 테두리
    d.rounded_rectangle(box, radius=radius, outline=GOLD, width=1)
    return img, x, y


def main():
    img, card_x, card_y = paste_card(background())
    img = img.convert("RGBA")

    # ── 브랜드 로고 ──
    draw_logo(img, 118, 122, 40, WHITE + (255,))

    d = ImageDraw.Draw(img)

    # 바깥 금빛 실선 액자
    d.rectangle([22, 22, W - 23, H - 23], outline=blend(NAVY, GOLD, 0.38), width=1)
    brand_y = 88
    f_brand = font(34)
    x = 180
    x += spaced(d, (x, brand_y), "리더스부동산", f_brand, WHITE) + 4
    x += spaced(d, (x, brand_y), "·", f_brand, blend(NAVY, GOLD, 0.8)) + 8
    spaced(d, (x, brand_y), "리더스행정사", f_brand, GOLD_SOFT)
    spaced(d, (182, brand_y + 46), "LEADERS REAL ESTATE", font(14), GOLD, gap=4.2)

    # ── 헤드라인 ──
    d.line([(78, 214), (178, 214)], fill=GOLD, width=2)
    spaced(d, (78, 236), "VIP 매물 브리핑", font(19), GOLD_SOFT, gap=2.4)
    d.text((76, 274), "고객님께 드리는", font=font(44), fill=WHITE)
    d.text((76, 326), "매물 브리핑", font=font(44), fill=WHITE)
    d.text((78, 398), "공인중개사 × 행정사가 권리·건축물대장을", font=font(20), fill=MUTED)
    d.text((78, 428), "직접 확인한 매물만 담았습니다", font=font(20), fill=MUTED)

    # ── 명함 아래 정보 ──
    d.line([(78, 478), (300, 478)], fill=blend(NAVY, GOLD, 0.55), width=1)
    d.text((76, 492), "대표 공인중개사 주현지", font=font(22), fill=WHITE)
    d.text((78, 528), "리더스행정사 행정사 황재현", font=font(17), fill=GOLD_SOFT)
    d.text((78, 558), "010-8913-1255 · 02-423-7797", font=font(17), fill=GOLD_SOFT)
    d.text((78, 584), "서울시 송파구 가락로 79, 106호", font=font(17), fill=MUTED)

    out = os.path.join(STATIC, "leaders_og.png")
    img.convert("RGB").save(out, "PNG", optimize=True)
    print(f"저장: {out} ({img.width}x{img.height})")


if __name__ == "__main__":
    main()
