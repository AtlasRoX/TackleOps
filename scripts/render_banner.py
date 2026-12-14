"""Render the README banner: assets/banner.svg and assets/banner.png (2560x800).

The banner reuses the shapes in assets/logo.svg and assets/Tackle-wordmark.svg, so edit
those first and rerun this script to keep the three consistent.

Run: python scripts/render_banner.py [--chrome PATH] [--svg-only]
The PNG needs Playwright (`pip install playwright`) and a Chromium build: either run
`playwright install chromium` or pass --chrome with the path of an installed Chrome.
"""

import argparse
import math
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TEAL, DEEP, AQUA, CORAL, PALE, INK = (
    "#0F3D3E",
    "#0A2A2B",
    "#5ED3C4",
    "#FF7A59",
    "#DFF6F2",
    "#F2FBF9",
)
W, H = 1280, 400
FONT = "'Segoe UI', Inter, 'Helvetica Neue', Arial, sans-serif"


def build_svg(root: Path = ROOT) -> str:
    """The banner as an SVG document."""
    logo = (root / "assets/logo.svg").read_text()
    mark = logo[logo.index('<rect x="364"') : logo.index("</svg>")]
    word = (root / "assets/Tackle-wordmark.svg").read_text()
    glyphs = word[word.index("<g transform") : word.rindex("</g>") + 4]

    # Loop diagram: four steps on a circle, clockwise from the top.
    cx, cy, r = 1052, 200, 112
    steps = [("run", -90), ("edit", 0), ("select", 90), ("learn", 180)]
    nodes, labels = [], []
    for name, deg in steps:
        a = math.radians(deg)
        x, y = cx + r * math.cos(a), cy + r * math.sin(a)
        nodes.append(
            f'<circle cx="{x:.1f}" cy="{y:.1f}" r="15" fill="{DEEP}" stroke="{AQUA}" stroke-width="5"/>'
        )
        dx, dy, anchor = {
            -90: (0, -30, "middle"),
            0: (30, 7, "start"),
            90: (0, 44, "middle"),
            180: (-30, 7, "end"),
        }[deg]
        labels.append(
            f'<text x="{x + dx:.1f}" y="{y + dy:.1f}" text-anchor="{anchor}" font-family="{FONT}" '
            f'font-size="19" font-weight="600" fill="{INK}" letter-spacing="0.5">{name}</text>'
        )
    # Arrow heads midway between nodes, tangent to the circle, pointing clockwise.
    arrows = []
    for deg in (-45, 45, 135, 225):
        a = math.radians(deg)
        x, y = cx + r * math.cos(a), cy + r * math.sin(a)
        rot = deg + 90
        arrows.append(
            f'<path d="M -9 -8 L 5 0 L -9 8" transform="translate({x:.1f} {y:.1f}) rotate({rot})" '
            f'fill="none" stroke="{CORAL}" stroke-width="5" stroke-linecap="round" '
            f'stroke-linejoin="round"/>'
        )

    pills = ["Improves its own harness", "Blind selection", "Exports to OpenCode &amp; Codex"]
    pill_svg, x = [], 312
    for text in pills:
        w = 30 + len(text.replace("&amp;", "&")) * 7.9
        pill_svg.append(
            f'<rect x="{x}" y="318" width="{w:.0f}" height="36" rx="18" fill="{AQUA}" '
            f'fill-opacity="0.10" stroke="{AQUA}" stroke-opacity="0.55" stroke-width="1.5"/>'
            f'<text x="{x + w / 2:.0f}" y="342" text-anchor="middle" font-family="{FONT}" '
            f'font-size="15.5" font-weight="600" fill="{PALE}">{text}</text>'
        )
        x += w + 12

    svg = f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}">
  <title>Tackle: describe your work, get an agent that keeps getting better</title>
  <defs>
    <linearGradient id="bg" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0" stop-color="{TEAL}"/>
      <stop offset="1" stop-color="{DEEP}"/>
    </linearGradient>
    <radialGradient id="glow" cx="{cx / W:.3f}" cy="0.5" r="0.32">
      <stop offset="0" stop-color="{AQUA}" stop-opacity="0.20"/>
      <stop offset="1" stop-color="{AQUA}" stop-opacity="0"/>
    </radialGradient>
    <pattern id="dots" width="24" height="24" patternUnits="userSpaceOnUse">
      <circle cx="2" cy="2" r="1.3" fill="{AQUA}" fill-opacity="0.09"/>
    </pattern>
    <clipPath id="card"><rect width="{W}" height="{H}" rx="28"/></clipPath>
  </defs>
  <g clip-path="url(#card)">
    <rect width="{W}" height="{H}" fill="url(#bg)"/>
    <rect width="{W}" height="{H}" fill="url(#dots)"/>
    <rect width="{W}" height="{H}" fill="url(#glow)"/>
    <rect y="{H - 8}" width="{W}" height="8" fill="{CORAL}"/>
  </g>
  <g transform="translate(56 88) scale(0.2195)">
    <rect x="64" y="64" width="896" height="896" rx="224" fill="#134A4B" stroke="{AQUA}"
          stroke-opacity="0.35" stroke-width="10"/>
    {mark}
  </g>
  <g transform="translate(277 78) scale(0.2)">
    {glyphs}
  </g>
  <text x="312" y="242" font-family="{FONT}" font-size="25" fill="{PALE}">Describe your work. Get an agent that</text>
  <text x="312" y="276" font-family="{FONT}" font-size="25" fill="{PALE}">keeps getting <tspan fill="{CORAL}" font-weight="700">better</tspan>.</text>
  {"".join(pill_svg)}
  <circle cx="{cx}" cy="{cy}" r="{r}" fill="none" stroke="{CORAL}" stroke-width="5"
          stroke-dasharray="2 13" stroke-linecap="round"/>
  {"".join(arrows)}
  {"".join(nodes)}
  {"".join(labels)}
  <text x="{cx}" y="{cy - 4}" text-anchor="middle" font-family="{FONT}" font-size="15"
        fill="{AQUA}" letter-spacing="2" font-weight="600">EVERY</text>
  <text x="{cx}" y="{cy + 18}" text-anchor="middle" font-family="{FONT}" font-size="15"
        fill="{AQUA}" letter-spacing="2" font-weight="600">TASK</text>
</svg>
"""
    return svg


def render_png(svg: str, out: Path, chrome: str | None = None) -> None:
    """Screenshot the SVG at 2x so text stays sharp on high-density screens."""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=chrome) if chrome else p.chromium.launch()
        page = browser.new_page(viewport={"width": W, "height": H}, device_scale_factor=2)
        page.set_content(f"<html><body style='margin:0;background:transparent'>{svg}</body></html>")
        page.locator("svg").screenshot(path=str(out), omit_background=True)
        browser.close()


def main(argv=None) -> int:
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument("--chrome", help="path of an installed Chrome or Chromium executable")
    p.add_argument("--svg-only", action="store_true", help="write the SVG and skip the PNG")
    args = p.parse_args(argv)
    svg = build_svg()
    (ROOT / "assets/banner.svg").write_text(svg, encoding="utf-8")
    print("wrote assets/banner.svg")
    if not args.svg_only:
        render_png(svg, ROOT / "assets/banner.png", args.chrome)
        print("wrote assets/banner.png")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
