"""Jellybear's logo: writes docs/logo/jellybear-a-jelly-{transparent,backdrop}.svg and renders
the backdrop one to the add-on's icon.png (512 px) with Playwright's Chromium:

    pip install playwright && playwright install chromium
    python tools/make_icon.py

The gummy bear is variant a-jelly of the logo round of 2026-11-30."""
import base64
import pathlib

ROOT = pathlib.Path(__file__).resolve().parent.parent
LOGO = ROOT / "docs" / "logo"
ICON = ROOT / "plugin.video.jellybear" / "icon.png"

PURPLE = "#AA5CC3"


def bear_parts(wave=False):
    left_arm = '<ellipse cx="146" cy="296" rx="38" ry="58" transform="rotate(28 146 296)"/>'
    if wave:
        left_arm = '<ellipse cx="140" cy="226" rx="36" ry="60" transform="rotate(-38 140 226)"/>'
    body = '<ellipse cx="256" cy="334" rx="120" ry="124"/>'
    limbs = left_arm + '<ellipse cx="366" cy="296" rx="38" ry="58" transform="rotate(-28 366 296)"/>' \
        '<ellipse cx="190" cy="438" rx="54" ry="46"/><ellipse cx="322" cy="438" rx="54" ry="46"/>'
    head = '<circle cx="170" cy="96" r="44"/><circle cx="342" cy="96" r="44"/><ellipse cx="256" cy="162" rx="112" ry="94"/>'
    return body, limbs, head

def bear_shapes(wave=False):
    """Silhouette primitives in a 512 box, solid fill (used as mask/clip)."""
    left_arm = '<ellipse cx="146" cy="296" rx="38" ry="58" transform="rotate(28 146 296)"/>'
    if wave:
        left_arm = '<ellipse cx="140" cy="226" rx="36" ry="60" transform="rotate(-38 140 226)"/>'
    return f"""
    <circle cx="170" cy="96" r="44"/>
    <circle cx="342" cy="96" r="44"/>
    <ellipse cx="256" cy="162" rx="112" ry="94"/>
    <ellipse cx="256" cy="334" rx="120" ry="124"/>
    {left_arm}
    <ellipse cx="366" cy="296" rx="38" ry="58" transform="rotate(-28 366 296)"/>
    <ellipse cx="190" cy="438" rx="54" ry="46"/>
    <ellipse cx="322" cy="438" rx="54" ry="46"/>
    """

def gummy_filter(fid, shade, rim):
    return f"""
  <filter id="{fid}" x="-10%" y="-10%" width="120%" height="120%" color-interpolation-filters="sRGB">
    <feGaussianBlur in="SourceAlpha" stdDeviation="18" result="b"/>
    <feComposite in="SourceAlpha" in2="b" operator="arithmetic" k2="1" k3="-1" result="edge"/>
    <feFlood flood-color="{shade}" flood-opacity="0.75"/>
    <feComposite in2="edge" operator="in" result="shadeEdge"/>
    <feOffset in="SourceAlpha" dx="-9" dy="-9" result="off"/>
    <feComposite in="SourceAlpha" in2="off" operator="out" result="rimBand"/>
    <feGaussianBlur in="rimBand" stdDeviation="3" result="rimSoft"/>
    <feComposite in="rimSoft" in2="SourceAlpha" operator="in" result="rimIn"/>
    <feFlood flood-color="{rim}" flood-opacity="0.8"/>
    <feComposite in2="rimIn" operator="in" result="rimLight"/>
    <feMerge><feMergeNode in="SourceGraphic"/><feMergeNode in="shadeEdge"/><feMergeNode in="rimLight"/></feMerge>
  </filter>"""

def gloss(op=1.0):
    return f"""
    <g fill="#fff">
      <path d="M176 128 C186 96 222 80 256 82 C226 92 204 108 192 138 C188 148 172 142 176 128Z" opacity="{0.85*op:.2f}"/>
      <circle cx="170" cy="178" r="8" opacity="{0.7*op:.2f}"/>
      <path d="M168 296 C170 266 184 248 200 240 C190 262 186 288 190 330 C192 346 166 340 168 290Z" opacity="{0.45*op:.2f}"/>
      <ellipse cx="156" cy="84" rx="14" ry="8" transform="rotate(-40 156 84)" opacity="{0.6*op:.2f}"/>
      <ellipse cx="328" cy="84" rx="14" ry="8" transform="rotate(-40 328 84)" opacity="{0.5*op:.2f}"/>
      <ellipse cx="170" cy="424" rx="16" ry="8" transform="rotate(-25 170 424)" opacity="{0.45*op:.2f}"/>
    </g>"""

def face(ink, snout=True, smile=False):
    out = ""
    if snout:
        out += '<ellipse cx="256" cy="200" rx="44" ry="32" fill="#fff" opacity="0.22"/>'
    out += f'<ellipse cx="256" cy="188" rx="15" ry="10" fill="{ink}" opacity="0.7"/>'
    out += f'<circle cx="212" cy="154" r="10" fill="{ink}" opacity="0.75"/><circle cx="300" cy="154" r="10" fill="{ink}" opacity="0.7"/>'
    if smile:
        out += f'<path d="M238 212 Q256 228 274 212" fill="none" stroke="{ink}" stroke-width="7" stroke-linecap="round" opacity="0.75"/>'
    return out

def gummy_bear(uid, c1, c2, shade, rim, glow, extra="", wave=False, op=0.94):
    """A translucent gummy bear group. uid keeps defs unique when several bears share one svg."""
    body, limbs, head = bear_parts(wave)
    return f"""
  <defs>
    <clipPath id="clip{uid}">{bear_shapes(wave)}</clipPath>
    <linearGradient id="g{uid}" gradientUnits="userSpaceOnUse" x1="150" y1="60" x2="370" y2="480">
      <stop offset="0" stop-color="{c1}"/><stop offset="1" stop-color="{c2}"/>
    </linearGradient>
    <radialGradient id="glow{uid}" gradientUnits="userSpaceOnUse" cx="236" cy="300" r="200">
      <stop offset="0" stop-color="{glow}" stop-opacity="0.38"/>
      <stop offset="0.6" stop-color="{glow}" stop-opacity="0.12"/>
      <stop offset="1" stop-color="{glow}" stop-opacity="0"/>
    </radialGradient>
    {gummy_filter("f"+uid, shade, rim)}
    <filter id="ds{uid}" x="-20%" y="-20%" width="140%" height="150%">
      <feDropShadow dx="0" dy="7" stdDeviation="7" flood-color="{shade}" flood-opacity="0.45"/>
    </filter>
  </defs>
  <g opacity="{op}">
    <g filter="url(#f{uid})">
      <g fill="url(#g{uid})" clip-path="url(#clip{uid})">
        {body}
        <g filter="url(#ds{uid})">{limbs}</g>
        <g filter="url(#ds{uid})">{head}</g>
      </g>
    </g>
    <g clip-path="url(#clip{uid})">
      <rect x="40" y="40" width="432" height="440" fill="url(#glow{uid})"/>
      {extra}
      {gloss()}
    </g>
  </g>"""

def backdrop(inner, glow_color):
    return f"""
  <defs>
    <linearGradient id="bd" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0" stop-color="#1f1b2e"/><stop offset="1" stop-color="#0e0e14"/>
    </linearGradient>
    <radialGradient id="bdglow" cx="0.5" cy="0.55" r="0.5">
      <stop offset="0" stop-color="{glow_color}" stop-opacity="0.35"/>
      <stop offset="1" stop-color="{glow_color}" stop-opacity="0"/>
    </radialGradient>
  </defs>
  <rect width="512" height="512" rx="104" fill="url(#bd)"/>
  <rect width="512" height="512" rx="104" fill="url(#bdglow)"/>
  <g transform="translate(256 262) scale(0.86) translate(-256 -272)">{inner}</g>"""

def svg(body):
    return f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512" width="512" height="512">{body}\n</svg>\n'

# --- variants -------------------------------------------------------------
def v_jelly():
    return gummy_bear("a", "#B45FD8", "#1E9FE0", "#3a1360", "#9fe6ff", "#ffe6ff", extra=face("#3a1a6a"))


def write_svgs():
    inner = v_jelly()
    files = {}
    for kind, body in (("transparent", inner), ("backdrop", backdrop(inner, PURPLE))):
        path = LOGO / f"jellybear-a-jelly-{kind}.svg"
        path.write_text(svg(body))
        files[kind] = path
    return files


def render(svg_path, png_path, size=512):
    from playwright.sync_api import sync_playwright
    src = "data:image/svg+xml;base64," + base64.b64encode(svg_path.read_bytes()).decode()
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(device_scale_factor=1)
        page.set_viewport_size({"width": size, "height": size})
        page.set_content(f'<html><body style="margin:0;background:transparent"><img src="{src}" '
                         f'width="{size}" height="{size}" style="display:block"></body></html>')
        page.wait_for_load_state("load")
        page.screenshot(path=str(png_path), omit_background=True)
        browser.close()


if __name__ == "__main__":
    render(write_svgs()["backdrop"], ICON)
