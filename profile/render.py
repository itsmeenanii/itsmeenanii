#!/usr/bin/env python3
"""Generate animated, GitHub-sandbox-safe SVG profile cards into profile/cards/."""

from __future__ import annotations

import base64
import colorsys
import datetime as dt
import html
import io
import json
import math
import os
import re
import sys
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from fontTools import subset as ft_subset
from fontTools.ttLib import TTFont
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent
CARDS_DIR = ROOT / "cards"
FONTS_DIR = ROOT / "fonts"
ICONS_PATH = ROOT / "icons.json"
CONFIG_PATH = ROOT / "config.json"

# Palette constants (charcoal + warm organic accents; never purple or cyan neon)
BG_DARK = "#0F1012"
BG_ELEVATED = "#16181C"
BG_SURFACE = "#1C1E22"
BORDER = "#26292E"
TEXT_MAIN = "#F3EEE6"
TEXT_MUTED = "#A29C94"

TANGERINE = "#FF8A3D"
BUTTER = "#FFD45C"
SAGE = "#8FD694"
BLUSH = "#FF9EB1"

ACCENTS = {
    "tangerine": TANGERINE,
    "blush": BLUSH,
    "sage": SAGE,
    "butter": BUTTER,
}

HEAT = ["#1C1E22", "#2E4429", "#4C7A38", "#8FD694", "#FFD45C", "#FF8A3D"]


def esc(text: Any) -> str:
    """Escape XML special characters safely without double-escaping."""
    s = str(text)
    return (
        s.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
        .replace("'", "&#39;")
    )


def hex_to_rgb(hx: str) -> tuple[int, int, int]:
    hx = hx.lstrip("#")
    if len(hx) == 3:
        hx = "".join(c * 2 for c in hx)
    return int(hx[0:2], 16), int(hx[2:4], 16), int(hx[4:6], 16)


def rgb_to_hex(r: int, g: int, b: int) -> str:
    return f"#{max(0, min(255, r)):02X}{max(0, min(255, g)):02X}{max(0, min(255, b)):02X}"


def adjust_brand_color_for_cream(hx: str) -> str:
    """Darken very light brand colours so icons remain legible on cream 3D spheres."""
    r, g, b = hex_to_rgb(hx)
    lum = (0.2126 * r + 0.7152 * g + 0.0722 * b) / 255.0
    if lum > 0.62:
        h, l, s = colorsys.rgb_to_hls(r / 255.0, g / 255.0, b / 255.0)
        l = min(l, 0.36)
        nr, ng, nb = colorsys.hls_to_rgb(h, l, min(1.0, s * 1.1))
        return rgb_to_hex(int(nr * 255), int(ng * 255), int(nb * 255))
    return "#" + hx.lstrip("#").upper()


def adjust_brand_color_for_dark(hx: str) -> str:
    """Lighten dark brand colours so icons remain legible on charcoal badges."""
    r, g, b = hex_to_rgb(hx)
    lum = (0.2126 * r + 0.7152 * g + 0.0722 * b) / 255.0
    if lum < 0.35:
        return blend_hex("#" + hx.lstrip("#"), TEXT_MAIN, 0.65)
    return "#" + hx.lstrip("#").upper()


def shade_hex(hx: str, factor: float) -> str:
    r, g, b = hex_to_rgb(hx)
    return rgb_to_hex(int(r * factor), int(g * factor), int(b * factor))


def blend_hex(c1: str, c2: str, t: float) -> str:
    r1, g1, b1 = hex_to_rgb(c1)
    r2, g2, b2 = hex_to_rgb(c2)
    return rgb_to_hex(
        int(r1 + (r2 - r1) * t),
        int(g1 + (g2 - g1) * t),
        int(b1 + (b2 - b1) * t),
    )


class FontKit:
    """Loads local WOFF fonts, measures exact widths via hmtx, and subsets per card."""

    FONT_SPECS = {
        "bricolage-500": ("Bricolage Grotesque", 500, "bricolage-grotesque-latin-500-normal.woff"),
        "bricolage-700": ("Bricolage Grotesque", 700, "bricolage-grotesque-latin-700-normal.woff"),
        "bricolage-800": ("Bricolage Grotesque", 800, "bricolage-grotesque-latin-800-normal.woff"),
        "mono-400": ("Fragment Mono", 400, "fragment-mono-latin-400-normal.woff"),
    }

    def __init__(self, fonts_dir: Path) -> None:
        self.fonts_dir = fonts_dir
        self.metrics: dict[str, dict[str, Any]] = {}
        for key, (family, weight, fname) in self.FONT_SPECS.items():
            fpath = fonts_dir / fname
            tt = TTFont(str(fpath))
            upem = tt["head"].unitsPerEm
            cmap = tt.getBestCmap() or {}
            hmtx = tt["hmtx"].metrics
            space_g = cmap.get(32)
            space_adv = hmtx[space_g][0] if space_g and space_g in hmtx else int(upem * 0.45)
            self.metrics[key] = {
                "path": fpath,
                "family": family,
                "weight": weight,
                "upem": upem,
                "cmap": cmap,
                "hmtx": hmtx,
                "space_adv": space_adv,
            }

    def measure(self, font_key: str, text: str, size: float) -> float:
        m = self.metrics[font_key]
        upem = m["upem"]
        cmap = m["cmap"]
        hmtx = m["hmtx"]
        space_adv = m["space_adv"]
        total = 0.0
        for ch in text:
            code = ord(ch)
            gname = cmap.get(code)
            if gname and gname in hmtx:
                total += hmtx[gname][0]
            else:
                total += space_adv
        return total * size / upem

    def wrap_lines(self, font_key: str, text: str, size: float, max_width: float, max_lines: int = 2) -> list[str]:
        words = text.split()
        lines: list[str] = []
        cur = ""
        for w in words:
            cand = f"{cur} {w}".strip() if cur else w
            if self.measure(font_key, cand, size) <= max_width or not cur:
                cur = cand
            else:
                lines.append(cur)
                cur = w
                if len(lines) == max_lines - 1:
                    continue
        if cur:
            lines.append(cur)
        if len(lines) > max_lines:
            kept = lines[:max_lines]
            tail = kept[-1]
            while tail and self.measure(font_key, tail + "...", size) > max_width:
                tail = tail[:-1].rstrip()
            kept[-1] = tail + "..."
            return kept
        if len(lines) == max_lines and self.measure(font_key, lines[-1], size) > max_width:
            tail = lines[-1]
            while tail and self.measure(font_key, tail + "...", size) > max_width:
                tail = tail[:-1].rstrip()
            lines[-1] = tail + "..."
        return lines

    def truncate(self, font_key: str, text: str, size: float, max_width: float) -> str:
        if self.measure(font_key, text, size) <= max_width:
            return text
        t = text
        while t and self.measure(font_key, t + "...", size) > max_width:
            t = t[:-1].rstrip()
        return t + "..."

    def build_font_faces(self, used: dict[str, set[str]]) -> str:
        blocks: list[str] = []
        for key, chars in used.items():
            if not chars:
                continue
            m = self.metrics[key]
            text_chars = "".join(sorted(chars | {" ", "?", "."}))
            tt = TTFont(str(m["path"]))
            opts = ft_subset.Options()
            opts.flavor = "woff"
            opts.layout_features = ["kern", "liga", "calt"]
            opts.desubroutinize = True
            subsetter = ft_subset.Subsetter(opts)
            subsetter.populate(text=text_chars)
            subsetter.subset(tt)
            buf = io.BytesIO()
            tt.save(buf)
            b64 = base64.b64encode(buf.getvalue()).decode("ascii")
            blocks.append(
                f"@font-face {{ font-family: '{m['family']}'; font-style: normal; font-weight: {m['weight']}; "
                f"src: url('data:font/woff;base64,{b64}') format('woff'); }}"
            )
        return "\n    ".join(blocks)


class CardCanvas:
    """Helper collecting SVG elements, used font characters, and CSS rules for one card."""

    def __init__(self, width: int, height: int, fonts: FontKit, static: bool = False) -> None:
        self.w = width
        self.h = height
        self.fonts = fonts
        self.static = static
        self.used_chars: dict[str, set[str]] = {k: set() for k in fonts.FONT_SPECS}
        self.defs: list[str] = []
        self.css: list[str] = []
        self.body: list[str] = []

    def track(self, font_key: str, text: str) -> str:
        self.used_chars[font_key].update(text)
        return esc(text)

    def add_def(self, snippet: str) -> None:
        self.defs.append(snippet)

    def add_css(self, rule: str) -> None:
        self.css.append(rule)

    def add(self, snippet: str) -> None:
        self.body.append(snippet)

    def text(
        self,
        x: float,
        y: float,
        content: str,
        font_key: str = "bricolage-500",
        size: float = 16,
        fill: str = TEXT_MAIN,
        anchor: str = "start",
        cls: str = "",
        extra: str = "",
    ) -> str:
        m = self.fonts.metrics[font_key]
        escaped = self.track(font_key, content)
        cls_attr = f' class="{cls}"' if cls else ""
        anc_attr = f' text-anchor="{anchor}"' if anchor != "start" else ""
        ext_attr = f" {extra}" if extra else ""
        return (
            f'<text x="{x:.1f}" y="{y:.1f}" font-family="\'{m["family"]}\', sans-serif" '
            f'font-weight="{m["weight"]}" font-size="{size}" fill="{fill}"{anc_attr}{cls_attr}{ext_attr}>'
            f"{escaped}</text>"
        )

    def render(self) -> str:
        font_faces = self.fonts.build_font_faces(self.used_chars)
        reduced_motion_css = (
            "@media (prefers-reduced-motion: reduce) { "
            "* { animation: none !important; transition: none !important; } "
            ".rm-show { opacity: 1 !important; transform: none !important; } "
            ".rm-hide { opacity: 0 !important; } "
            "}"
        )
        css_text = "\n    ".join([font_faces, *self.css, reduced_motion_css])
        defs_block = "\n    ".join(self.defs)
        body_block = "\n  ".join(self.body)
        return (
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{self.w}" height="{self.h}" '
            f'viewBox="0 0 {self.w} {self.h}" role="img">\n'
            f"  <defs>\n    {defs_block}\n  </defs>\n"
            f"  <style>\n    {css_text}\n  </style>\n"
            f"  {body_block}\n"
            f"</svg>\n"
        )


def make_sample_avatar(initials: str = "NK") -> Image.Image:
    """Create a warm editorial portrait-style geometric fallback avatar."""
    size = 256
    img = Image.new("RGB", (size, size), hex_to_rgb("#16181C"))
    draw = ImageDraw.Draw(img)
    for y in range(size):
        t = y / size
        col = blend_hex("#221A15", "#131715", t)
        draw.line([(0, y), (size, y)], fill=hex_to_rgb(col))
    # Warm sun & abstract shoulder silhouette
    draw.ellipse([36, 26, 220, 210], fill=hex_to_rgb("#FF8A3D"))
    draw.ellipse([54, 44, 202, 192], fill=hex_to_rgb("#FFD45C"))
    draw.ellipse([78, 70, 178, 170], fill=hex_to_rgb("#1B1D22"))
    draw.ellipse([36, 174, 220, 290], fill=hex_to_rgb("#8FD694"))
    draw.ellipse([86, 82, 170, 166], fill=hex_to_rgb("#FF9EB1"))
    draw.ellipse([96, 92, 160, 156], fill=hex_to_rgb("#1B1D22"))
    # Stylized monogram bars
    draw.rectangle([104, 108, 114, 144], fill=hex_to_rgb(TEXT_MAIN))
    draw.polygon([(114, 108), (142, 144), (152, 144), (124, 108)], fill=hex_to_rgb(TANGERINE))
    draw.rectangle([142, 108, 152, 144], fill=hex_to_rgb(TEXT_MAIN))
    return img


def fetch_avatar(username: str) -> tuple[Image.Image, str]:
    """Fetch GitHub avatar PNG and return (PIL Image, base64 data URI)."""
    url = f"https://avatars.githubusercontent.com/{username}?s=256"
    img: Image.Image | None = None
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "profile-card-generator"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = resp.read()
        img = Image.open(io.BytesIO(data)).convert("RGB")
    except Exception:
        img = make_sample_avatar(username[:2].upper())

    w, h = img.size
    side = min(w, h)
    left = (w - side) // 2
    top = (h - side) // 2
    RESAMPLE = getattr(Image, "Resampling", Image)
    img = img.crop((left, top, left + side, top + side)).resize((220, 220), RESAMPLE.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return img, f"data:image/png;base64,{b64}"


def generate_sample_calendar(end_date: dt.date) -> list[list[dict[str, Any]]]:
    """Generate a realistic 53-week x 7-day sample contribution calendar."""
    # Start on Sunday 52 weeks prior
    days_since_sun = (end_date.weekday() + 1) % 7
    last_sun = end_date - dt.timedelta(days=days_since_sun)
    start_sun = last_sun - dt.timedelta(weeks=52)

    weeks: list[list[dict[str, Any]]] = []
    for w in range(53):
        col: list[dict[str, Any]] = []
        for d in range(7):
            cur = start_sun + dt.timedelta(weeks=w, days=d)
            if cur > end_date:
                continue
            # Deterministic organic wave + sprint bursts
            wave = math.sin(w * 0.42 + d * 0.7) + math.cos(w * 0.19 - d * 0.4)
            seed = ((w * 37 + d * 17 + cur.day * 13) % 19) / 19.0
            if w > 34:  # stronger recent semester activity
                wave += 0.65
            score = wave * 0.45 + seed * 1.15
            if cur >= end_date - dt.timedelta(days=7):
                cnt = 3 + (w + d) % 5
            elif w == 46 and d == 3:
                cnt = 14
            elif score < 0.55:
                cnt = 0
            elif score < 0.95:
                cnt = 1 + (w + d) % 2
            elif score < 1.35:
                cnt = 3 + (w * 3 + d) % 3
            elif score < 1.72:
                cnt = 6 + (w + d * 2) % 3
            else:
                cnt = 9 + (w + d) % 4
            col.append({"date": cur.isoformat(), "count": cnt, "weekday": d})
        weeks.append(col)
    return weeks


def scrape_achievements(username: str) -> list[dict[str, Any]]:
    """Scrape earned achievements and tiers from github.com/USERNAME?tab=achievements."""
    catalog = {
        "pull-shark": ("Pull Shark", "Merged pull requests"),
        "quickdraw": ("Quickdraw", "Fast issue or PR close"),
        "yolo": ("YOLO", "Merged PR without review"),
        "pair-extraordinaire": ("Pair Extraordinaire", "Co-authored commits"),
        "galaxy-brain": ("Galaxy Brain", "Accepted discussions"),
        "starstruck": ("Starstruck", "Popular repository"),
        "heart-on-your-sleeve": ("Heart On Your Sleeve", "Reacted with heart"),
        "open-sourcerer": ("Open Sourcerer", "Merged PRs to public repos"),
        "public-sponsor": ("Public Sponsor", "Sponsored open source"),
        "arctic-code-vault-contributor": ("Arctic Vault", "2020 code archive"),
    }
    url = f"https://github.com/{username}?tab=achievements"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            page = resp.read().decode("utf-8", errors="ignore")
        found: list[dict[str, Any]] = []
        seen: set[str] = set()
        for m in re.finditer(r"achievement=([a-z0-9-]+)", page):
            slug = m.group(1)
            if slug in seen or slug not in catalog:
                continue
            seen.add(slug)
            snippet = page[m.start() : m.start() + 600]
            tier_m = re.search(r">x(\d+)<", snippet)
            tier = f"x{tier_m.group(1)}" if tier_m else ""
            title, desc = catalog[slug]
            found.append({"slug": slug, "title": title, "desc": desc, "tier": tier})
        if found:
            return found[:6]
    except Exception:
        pass
    return []


def compute_streaks(weeks: list[list[dict[str, Any]]]) -> dict[str, Any]:
    days = [day for col in weeks for day in col]
    days.sort(key=lambda x: x["date"])
    total = sum(d["count"] for d in days)
    if not days:
        return {
            "total": 0,
            "total_range": "",
            "current": 0,
            "current_range": "",
            "longest": 0,
            "longest_range": "",
            "busiest": {"date": "", "count": 0, "col": 0, "row": 0},
        }

    # Longest streak
    best_len = 0
    best_s = best_e = days[0]["date"]
    cur_len = 0
    cur_s = days[0]["date"]
    for d in days:
        if d["count"] > 0:
            if cur_len == 0:
                cur_s = d["date"]
            cur_len += 1
            if cur_len >= best_len:
                best_len = cur_len
                best_s = cur_s
                best_e = d["date"]
        else:
            cur_len = 0

    # Current streak (allowing today == 0 if yesterday > 0)
    idx = len(days) - 1
    if days[idx]["count"] == 0 and idx > 0 and days[idx - 1]["count"] > 0:
        idx -= 1
    c_len = 0
    c_end = days[idx]["date"]
    c_start = days[idx]["date"]
    while idx >= 0 and days[idx]["count"] > 0:
        c_start = days[idx]["date"]
        c_len += 1
        idx -= 1

    # Busiest day with grid coordinates
    busiest = {"date": days[0]["date"], "count": -1, "col": 0, "row": 0}
    for ci, col in enumerate(weeks):
        for ri, d in enumerate(col):
            if d["count"] >= busiest["count"]:
                busiest = {"date": d["date"], "count": d["count"], "col": ci, "row": ri}

    def fmt_range(s: str, e: str) -> str:
        d1 = dt.date.fromisoformat(s)
        d2 = dt.date.fromisoformat(e)
        return f"{d1.strftime('%b %d, %Y')} - {d2.strftime('%b %d, %Y')}"

    return {
        "total": total,
        "total_range": fmt_range(days[0]["date"], days[-1]["date"]),
        "current": c_len,
        "current_range": fmt_range(c_start, c_end) if c_len else "No active streak",
        "longest": best_len,
        "longest_range": fmt_range(best_s, best_e) if best_len else "No streak recorded",
        "busiest": busiest,
    }


def fetch_github_data(username: str, token: str) -> dict[str, Any]:
    """Fetch live GitHub GraphQL telemetry, falling back cleanly to clearly labelled sample data."""
    today = dt.date.today()
    sample_weeks = generate_sample_calendar(today)
    sample_data: dict[str, Any] = {
        "is_sample": True,
        "username": username,
        "followers": 18,
        "stars": 42,
        "repos": 14,
        "contributed_to": 6,
        "commits": 386,
        "prs": 29,
        "issues": 17,
        "years": 2,
        "weeks": sample_weeks,
        "languages": [
            {"name": "Python", "bytes": 468000, "pct": 54.2, "color": "#FF8A3D"},
            {"name": "Java", "bytes": 195000, "pct": 22.6, "color": "#FFD45C"},
            {"name": "SQL", "bytes": 92000, "pct": 10.7, "color": "#8FD694"},
            {"name": "HTML/CSS", "bytes": 68000, "pct": 7.9, "color": "#FF9EB1"},
            {"name": "C", "bytes": 40000, "pct": 4.6, "color": "#C4BDB2"},
        ],
        "achievements": [
            {"slug": "pull-shark", "title": "Pull Shark", "desc": "Merged pull requests", "tier": "x2"},
            {"slug": "quickdraw", "title": "Quickdraw", "desc": "Fast issue close", "tier": ""},
            {"slug": "yolo", "title": "YOLO", "desc": "Direct merge hero", "tier": ""},
            {"slug": "pair-extraordinaire", "title": "Pair Coder", "desc": "Co-authored commits", "tier": "x2"},
            {"slug": "starstruck", "title": "Starstruck", "desc": "Repo stars earned", "tier": ""},
            {"slug": "galaxy-brain", "title": "Galaxy Brain", "desc": "Helpful answers", "tier": "x3"},
        ],
        "achievements_sample": True,
    }

    scraped_ach = scrape_achievements(username)
    if scraped_ach:
        sample_data["achievements"] = scraped_ach
        sample_data["achievements_sample"] = False

    if token:
        query = """
        query($login: String!) {
          user(login: $login) {
            createdAt
            followers { totalCount }
            repositories(first: 100, ownerAffiliations: OWNER, isFork: false) {
              totalCount
              nodes {
                stargazerCount
                languages(first: 10, orderBy: {field: SIZE, direction: DESC}) {
                  edges { size node { name color } }
                }
              }
            }
            repositoriesContributedTo(first: 1) { totalCount }
            pullRequests(first: 1) { totalCount }
            issues(first: 1) { totalCount }
            contributionsCollection {
              totalCommitContributions
              restrictedContributionsCount
              contributionCalendar {
                totalContributions
                weeks {
                  contributionDays { date contributionCount weekday }
                }
              }
            }
          }
        }
        """
        try:
            payload = json.dumps({"query": query, "variables": {"login": username}}).encode("utf-8")
            req = urllib.request.Request(
                "https://api.github.com/graphql",
                data=payload,
                headers={
                    "Authorization": f"bearer {token}",
                    "Content-Type": "application/json",
                    "User-Agent": "profile-card-generator",
                },
            )
            with urllib.request.urlopen(req, timeout=15) as resp:
                res = json.loads(resp.read().decode("utf-8"))
            u = (res.get("data") or {}).get("user")
            if u:
                cc = u["contributionsCollection"]
                cal = cc["contributionCalendar"]
                total_contribs = cal["totalContributions"]
                # Use live data if account has meaningful telemetry; otherwise keep sample preview
                if total_contribs > 0 or u["repositories"]["totalCount"] > 1:
                    weeks_live: list[list[dict[str, Any]]] = []
                    for w in cal["weeks"]:
                        weeks_live.append(
                            [
                                {
                                    "date": d["date"],
                                    "count": d["contributionCount"],
                                    "weekday": d["weekday"],
                                }
                                for d in w["contributionDays"]
                            ]
                        )
                    lang_bytes: dict[str, int] = {}
                    stars = 0
                    for repo in u["repositories"]["nodes"]:
                        stars += repo.get("stargazerCount", 0)
                        for edge in (repo.get("languages") or {}).get("edges") or []:
                            lname = edge["node"]["name"]
                            lang_bytes[lname] = lang_bytes.get(lname, 0) + edge["size"]
                    lang_palette = [TANGERINE, BUTTER, SAGE, BLUSH, "#C4BDB2"]
                    sorted_langs = sorted(lang_bytes.items(), key=lambda x: x[1], reverse=True)
                    top_langs = sorted_langs[:4]
                    if len(sorted_langs) > 4:
                        other_b = sum(b for _, b in sorted_langs[4:])
                        top_langs.append(("Other", other_b))
                    total_b = sum(b for _, b in top_langs) or 1
                    langs_out = [
                        {
                            "name": name,
                            "bytes": b,
                            "pct": round(b * 100.0 / total_b, 1),
                            "color": lang_palette[i % len(lang_palette)],
                        }
                        for i, (name, b) in enumerate(top_langs)
                    ]
                    created = dt.date.fromisoformat(u["createdAt"][:10])
                    years = max(1, round((today - created).days / 365.25, 1))
                    live = {
                        "is_sample": False,
                        "username": username,
                        "followers": u["followers"]["totalCount"],
                        "stars": stars,
                        "repos": u["repositories"]["totalCount"],
                        "contributed_to": u["repositoriesContributedTo"]["totalCount"],
                        "commits": cc["totalCommitContributions"] + cc["restrictedContributionsCount"],
                        "prs": u["pullRequests"]["totalCount"],
                        "issues": u["issues"]["totalCount"],
                        "years": years,
                        "weeks": weeks_live,
                        "languages": langs_out if langs_out else sample_data["languages"],
                        "achievements": scraped_ach if scraped_ach else sample_data["achievements"],
                        "achievements_sample": not bool(scraped_ach),
                    }
                    live["streaks"] = compute_streaks(live["weeks"])
                    return live
        except Exception:
            pass

    sample_data["streaks"] = compute_streaks(sample_data["weeks"])
    return sample_data


def heat_level(count: int, max_count: int) -> int:
    if count <= 0:
        return 0
    ratio = count / max(1, max_count)
    if ratio <= 0.18:
        return 1
    if ratio <= 0.40:
        return 2
    if ratio <= 0.65:
        return 3
    if ratio <= 0.85:
        return 4
    return 5


def draw_card_frame(c: CardCanvas, r: int = 18, fill: str = BG_DARK, stroke: str = BORDER) -> None:
    c.add(
        f'<rect x="0.5" y="0.5" width="{c.w - 1}" height="{c.h - 1}" rx="{r}" ry="{r}" '
        f'fill="{fill}" stroke="{stroke}" stroke-width="1"/>'
    )


def icon_group(
    icons: dict[str, Any],
    slug: str,
    cx: float,
    cy: float,
    size: float,
    fill: str | None = None,
    opacity: float = 1.0,
) -> str:
    ic = icons.get(slug) or icons["github"]
    color = fill if fill else adjust_brand_color_for_cream(ic["hex"])
    scale = size / 24.0
    tx = cx - size / 2.0
    ty = cy - size / 2.0
    op_attr = f' opacity="{opacity:.2f}"' if opacity < 0.999 else ""
    return (
        f'<g transform="translate({tx:.2f},{ty:.2f}) scale({scale:.4f})"{op_attr}>'
        f'<path d="{ic["path"]}" fill="{color}"/></g>'
    )


# ---------------------------------------------------------------------------
# CARD 1: Header (Avatar mosaic + halo + orbit + terminal whoami + typewriter)
# ---------------------------------------------------------------------------
def render_header(
    cfg: dict[str, Any],
    gh: dict[str, Any],
    icons: dict[str, Any],
    fonts: FontKit,
    avatar_img: Image.Image,
    avatar_uri: str,
    static: bool,
) -> str:
    c = CardCanvas(1280, 440, fonts, static=static)
    draw_card_frame(c)

    # Subtle ambient top-right warm radial glow
    c.add_def(
        '<radialGradient id="hdr-glow" cx="78%" cy="18%" r="55%">'
        '<stop offset="0%" stop-color="#FF8A3D" stop-opacity="0.11"/>'
        '<stop offset="55%" stop-color="#FFD45C" stop-opacity="0.03"/>'
        '<stop offset="100%" stop-color="#0F1012" stop-opacity="0"/>'
        "</radialGradient>"
    )
    c.add('<rect x="1" y="1" width="1278" height="438" rx="17" fill="url(#hdr-glow)"/>')

    cx, cy = 228.0, 218.0
    av_r = 92.0

    # Spinning tangerine-butter-sage gradient ring
    c.add_def(
        '<linearGradient id="ring-grad" x1="0%" y1="0%" x2="100%" y2="100%">'
        '<stop offset="0%" stop-color="#FF8A3D"/>'
        '<stop offset="50%" stop-color="#FFD45C"/>'
        '<stop offset="100%" stop-color="#8FD694"/>'
        "</linearGradient>"
    )
    c.add_def(f'<clipPath id="av-clip"><circle cx="{cx}" cy="{cy}" r="{av_r}"/></clipPath>')
    c.add_def(
        '<linearGradient id="scan-grad" x1="0%" y1="0%" x2="100%" y2="100%">'
        '<stop offset="0%" stop-color="#FFFFFF" stop-opacity="0"/>'
        '<stop offset="45%" stop-color="#FFD45C" stop-opacity="0"/>'
        '<stop offset="50%" stop-color="#FFFFFF" stop-opacity="0.58"/>'
        '<stop offset="55%" stop-color="#FF8A3D" stop-opacity="0.18"/>'
        '<stop offset="100%" stop-color="#FFFFFF" stop-opacity="0"/>'
        "</linearGradient>"
    )

    if not static:
        c.add_css(
            f"@keyframes ringSpin {{ from {{ transform: rotate(0deg); }} to {{ transform: rotate(360deg); }} }} "
            f".hdr-ring {{ transform-origin: {cx}px {cy}px; animation: ringSpin 12s linear infinite; }} "
            f"@keyframes orbitSpin {{ from {{ transform: rotate(0deg); }} to {{ transform: rotate(360deg); }} }} "
            f"@keyframes orbitCounter {{ from {{ transform: rotate(0deg); }} to {{ transform: rotate(-360deg); }} }} "
            f".orbit-wheel {{ transform-origin: {cx}px {cy}px; animation: orbitSpin 28s linear infinite; }} "
            f"@keyframes tileFly {{ "
            f"0% {{ opacity: 0; transform: translate(var(--dx), var(--dy)) rotate(var(--r)) scale(0.35); }} "
            f"18% {{ opacity: 1; transform: translate(0px, 0px) rotate(0deg) scale(1); }} "
            f"38% {{ opacity: 1; transform: translate(0px, 0px) rotate(0deg) scale(1); }} "
            f"46% {{ opacity: 0; transform: translate(0px, 0px) rotate(0deg) scale(1); }} "
            f"78% {{ opacity: 0; transform: translate(0px, 0px) rotate(0deg) scale(1); }} "
            f"82% {{ opacity: 1; transform: translate(0px, 0px) rotate(0deg) scale(1); }} "
            f"96% {{ opacity: 0; transform: translate(var(--dx), var(--dy)) rotate(var(--r)) scale(0.3); }} "
            f"100% {{ opacity: 0; transform: translate(var(--dx), var(--dy)) rotate(var(--r)) scale(0.35); }} "
            f"}} "
            f".av-tile {{ transform-box: fill-box; transform-origin: center; animation: tileFly 14s cubic-bezier(.22,.9,.3,1) infinite; }} "
            f"@keyframes photoShow {{ "
            f"0%, 34% {{ opacity: 0; }} 44%, 78% {{ opacity: 1; }} 84%, 100% {{ opacity: 0; }} "
            f"}} "
            f".av-photo {{ animation: photoShow 14s ease-in-out infinite; }} "
            f"@keyframes scanMove {{ "
            f"0%, 44% {{ opacity: 0; transform: translate(-180px, -180px); }} "
            f"48% {{ opacity: 1; }} "
            f"62% {{ opacity: 1; transform: translate(180px, 180px); }} "
            f"66%, 100% {{ opacity: 0; transform: translate(180px, 180px); }} "
            f"}} "
            f".av-scan {{ animation: scanMove 14s ease-in-out infinite; }} "
            f"@keyframes pulseDot {{ 0%, 100% {{ r: 4.2; opacity: 1; }} 50% {{ r: 5.5; opacity: 0.65; }} }} "
            f".status-dot {{ animation: pulseDot 2.4s ease-in-out infinite; }}"
        )

    # 1) Halo of 52 radial bars (weekly contributions)
    weeks = gh["weeks"]
    weekly_totals = [sum(d["count"] for d in col) for col in weeks][-52:]
    while len(weekly_totals) < 52:
        weekly_totals.insert(0, 0)
    max_wk = max(weekly_totals) or 1
    halo_inner = 122.0
    for i, wtot in enumerate(weekly_totals):
        ang = math.radians(-90 + i * (360.0 / 52.0))
        lvl = heat_level(wtot, max_wk)
        bar_len = 6.0 + (wtot / max_wk) * 24.0 if wtot > 0 else 5.0
        x1 = cx + math.cos(ang) * halo_inner
        y1 = cy + math.sin(ang) * halo_inner
        x2 = cx + math.cos(ang) * (halo_inner + bar_len)
        y2 = cy + math.sin(ang) * (halo_inner + bar_len)
        c.add(
            f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" '
            f'stroke="{HEAT[lvl]}" stroke-width="3.2" stroke-linecap="round"/>'
        )

    # 2) Dashed orbit circle + 8 orbiting tech logos
    orbit_r = 166.0
    c.add(
        f'<circle cx="{cx}" cy="{cy}" r="{orbit_r}" fill="none" stroke="{BORDER}" '
        f'stroke-width="1.3" stroke-dasharray="4 6"/>'
    )
    orbit_slugs = cfg["header_orbit_icons"][:8]
    c.add('<g class="orbit-wheel">')
    for i, slug in enumerate(orbit_slugs):
        ang = math.radians(-90 + i * 45.0)
        ox = cx + math.cos(ang) * orbit_r
        oy = cy + math.sin(ang) * orbit_r
        if not static:
            c.add_css(f".orb-ic-{i} {{ transform-origin: {ox:.1f}px {oy:.1f}px; animation: orbitCounter 28s linear infinite; }}")
        c.add(f'<g class="orb-ic-{i}">')
        c.add(f'<circle cx="{ox:.1f}" cy="{oy:.1f}" r="14.5" fill="{BG_ELEVATED}" stroke="{BORDER}" stroke-width="1.2"/>')
        orb_col = adjust_brand_color_for_dark(icons[slug]["hex"])
        c.add(icon_group(icons, slug, ox, oy, 16, fill=orb_col))
        c.add("</g>")
    c.add("</g>")

    # 3) Spinning gradient ring + dark avatar backplate
    c.add(f'<circle cx="{cx}" cy="{cy}" r="106" fill="none" stroke="{BORDER}" stroke-width="1.5"/>')
    c.add(
        f'<circle cx="{cx}" cy="{cy}" r="101" fill="none" stroke="url(#ring-grad)" '
        f'stroke-width="4" stroke-dasharray="220 45 95 35" stroke-linecap="round" class="hdr-ring"/>'
    )
    c.add(f'<circle cx="{cx}" cy="{cy}" r="{av_r}" fill="{BG_SURFACE}"/>')

    # 4) Circular Avatar: ~450 sampled tiles + real photo cross-fade + light scan sweep
    c.add('<g clip-path="url(#av-clip)">')
    if not static:
        # 24x24 grid across circle diameter -> ~448 tiles inside radius
        grid_n = 24
        tile_sz = (av_r * 2) / grid_n
        samp = avatar_img.resize((grid_n, grid_n), getattr(Image, "Resampling", Image).BILINEAR)
        px = samp.load()
        tile_idx = 0
        for gy in range(grid_n):
            for gx in range(grid_n):
                tx = (cx - av_r) + gx * tile_sz
                ty = (cy - av_r) + gy * tile_sz
                tcx = tx + tile_sz * 0.5 - cx
                tcy = ty + tile_sz * 0.5 - cy
                if tcx * tcx + tcy * tcy <= (av_r + 2) ** 2:
                    r_col, g_col, b_col = px[gx, gy]
                    col_hex = rgb_to_hex(r_col, g_col, b_col)
                    # Deterministic scatter offset radially outward + slight swirl
                    ang = math.atan2(tcy, tcx) + ((tile_idx % 7) - 3) * 0.28
                    dist = 75 + (tile_idx * 19) % 85
                    dx = math.cos(ang) * dist
                    dy = math.sin(ang) * dist
                    rot = ((tile_idx * 47) % 320) - 160
                    delay = (tile_idx % 12) * 0.055
                    c.add(
                        f'<rect x="{tx:.2f}" y="{ty:.2f}" width="{tile_sz + 0.5:.2f}" height="{tile_sz + 0.5:.2f}" '
                        f'fill="{col_hex}" class="av-tile" '
                        f'style="--dx:{dx:.1f}px;--dy:{dy:.1f}px;--r:{rot}deg;animation-delay:{delay:.2f}s"/>'
                    )
                    tile_idx += 1
        c.add(
            f'<image href="{avatar_uri}" x="{cx - av_r:.1f}" y="{cy - av_r:.1f}" '
            f'width="{av_r * 2:.1f}" height="{av_r * 2:.1f}" class="av-photo rm-show"/>'
        )
        c.add(
            f'<rect x="{cx - av_r - 20:.1f}" y="{cy - av_r - 20:.1f}" width="{av_r * 2 + 40:.1f}" '
            f'height="{av_r * 2 + 40:.1f}" fill="url(#scan-grad)" class="av-scan rm-hide"/>'
        )
    else:
        c.add(
            f'<image href="{avatar_uri}" x="{cx - av_r:.1f}" y="{cy - av_r:.1f}" '
            f'width="{av_r * 2:.1f}" height="{av_r * 2:.1f}"/>'
        )
    c.add("</g>")

    # Status bubble below-right of avatar
    st_text = cfg["status"]
    st_w = fonts.measure("mono-400", st_text, 11.5) + 34
    st_x = cx - st_w / 2.0
    st_y = cy + av_r + 14
    c.add(f'<rect x="{st_x:.1f}" y="{st_y:.1f}" width="{st_w:.1f}" height="26" rx="13" fill="{BG_ELEVATED}" stroke="{BORDER}"/>')
    c.add(f'<circle cx="{st_x + 14:.1f}" cy="{st_y + 13:.1f}" r="4.2" fill="{SAGE}" class="status-dot"/>')
    c.add(c.text(st_x + 25, st_y + 17, st_text, font_key="mono-400", size=11.5, fill=TEXT_MAIN))

    # ---------------- RIGHT COLUMN ----------------
    rx = 456.0
    # Terminal prompt line
    c.add(c.text(rx, 66, "~/github", font_key="mono-400", size=15, fill=SAGE))
    p_w = fonts.measure("mono-400", "~/github", 15)
    c.add(c.text(rx + p_w + 10, 66, "$", font_key="mono-400", size=15, fill=TANGERINE))
    c.add(c.text(rx + p_w + 26, 66, "whoami", font_key="mono-400", size=15, fill=TEXT_MUTED))

    # Name in Bricolage 800 at 70px
    name_txt = cfg["name"]
    c.add(c.text(rx, 144, name_txt, font_key="bricolage-800", size=70, fill=TEXT_MAIN))

    # Monospace typewriter cycling 4 roles with tangerine block cursor
    roles = cfg["roles"][:4]
    role_y = 192.0
    role_size = 20.0
    c.add(c.text(rx, role_y, ">", font_key="mono-400", size=role_size, fill=TANGERINE))
    type_x = rx + 22.0
    if static:
        c.add(c.text(type_x, role_y, roles[0], font_key="mono-400", size=role_size, fill=BUTTER))
        rw = fonts.measure("mono-400", roles[0], role_size)
        c.add(f'<rect x="{type_x + rw + 4:.1f}" y="{role_y - 16:.1f}" width="11" height="20" rx="2" fill="{TANGERINE}"/>')
    else:
        char_w = fonts.measure("mono-400", "M", role_size)
        # 16s cycle -> 4s slot per role
        c.add_css(
            "@keyframes cursorBlink { 0%, 49% { opacity: 1; } 50%, 100% { opacity: 0.15; } } "
            ".tw-cursor { animation: cursorBlink 0.75s steps(1) infinite; }"
        )
        for idx, role in enumerate(roles):
            n_chars = len(role)
            full_w = fonts.measure("mono-400", role, role_size)
            slot_s = idx * 25.0
            t_in = slot_s + 1.0
            t_typed = slot_s + 9.0
            t_hold = slot_s + 21.0
            t_out = slot_s + 24.0
            clip_id = f"tw-clip-{idx}"
            c.add_def(
                f'<clipPath id="{clip_id}">'
                f'<rect x="{type_x:.1f}" y="{role_y - 22:.1f}" width="0" height="30" class="tw-box-{idx}"/>'
                f"</clipPath>"
            )
            c.add_css(
                f"@keyframes twSlot{idx} {{ "
                f"0%, {slot_s:.1f}% {{ opacity: 0; }} "
                f"{t_in:.1f}%, {t_hold:.1f}% {{ opacity: 1; }} "
                f"{t_out:.1f}%, 100% {{ opacity: 0; }} "
                f"}} "
                f"@keyframes twWidth{idx} {{ "
                f"0%, {t_in:.1f}% {{ width: 0px; }} "
                f"{t_typed:.1f}%, {t_hold:.1f}% {{ width: {full_w + 2:.1f}px; }} "
                f"{t_out:.1f}%, 100% {{ width: 0px; }} "
                f"}} "
                f"@keyframes twCursor{idx} {{ "
                f"0%, {t_in:.1f}% {{ transform: translateX(0px); }} "
                f"{t_typed:.1f}%, {t_hold:.1f}% {{ transform: translateX({full_w + 4:.1f}px); }} "
                f"{t_out:.1f}%, 100% {{ transform: translateX(0px); }} "
                f"}} "
                f".tw-slot-{idx} {{ animation: twSlot{idx} 16s linear infinite; }} "
                f".tw-box-{idx} {{ animation: twWidth{idx} 16s steps({n_chars}) infinite; }} "
                f".tw-cur-{idx} {{ animation: twCursor{idx} 16s steps({n_chars}) infinite; }}"
            )
            cls_rm = " rm-show" if idx == 0 else " rm-hide"
            c.add(f'<g class="tw-slot-{idx}{cls_rm}">')
            c.add(f'<g clip-path="url(#{clip_id})">')
            c.add(c.text(type_x, role_y, role, font_key="mono-400", size=role_size, fill=BUTTER))
            c.add("</g>")
            c.add(
                f'<g class="tw-cur-{idx}"><rect x="{type_x:.1f}" y="{role_y - 16:.1f}" '
                f'width="11" height="20" rx="2" fill="{TANGERINE}" class="tw-cursor"/></g>'
            )
            c.add("</g>")

    # Info lines with small drawn icons (location, college, learning)
    info_y = 236.0
    # 1. Location pin
    c.add(
        f'<g transform="translate({rx:.1f}, {info_y - 14:.1f})">'
        f'<path d="M8 1C4.7 1 2 3.7 2 7c0 4.4 6 10 6 10s6-5.6 6-10c0-3.3-2.7-6-6-6zm0 8.2a2.2 2.2 0 1 1 0-4.4 2.2 2.2 0 0 1 0 4.4z" fill="{BLUSH}"/>'
        f"</g>"
    )
    c.add(c.text(rx + 26, info_y, cfg["location"], font_key="bricolage-500", size=15.5, fill=TEXT_MAIN))

    # 2. College cap
    col_y = info_y + 32.0
    c.add(
        f'<g transform="translate({rx:.1f}, {col_y - 14:.1f})">'
        f'<path d="M9 2L1 6l8 4 6.5-3.25V12H17V6L9 2zm-4.5 6.4V12c0 1.7 2 3 4.5 3s4.5-1.3 4.5-3V8.4L9 10.65 4.5 8.4z" fill="{SAGE}"/>'
        f"</g>"
    )
    col_txt = fonts.truncate("bricolage-500", cfg["college"], 15.5, 730)
    c.add(c.text(rx + 26, col_y, col_txt, font_key="bricolage-500", size=15.5, fill=TEXT_MAIN))

    # 3. Learning spark
    lrn_y = col_y + 32.0
    c.add(
        f'<g transform="translate({rx:.1f}, {lrn_y - 14:.1f})">'
        f'<path d="M8 1l1.8 4.4L14.5 7l-4.7 1.6L8 13 6.2 8.6 1.5 7l4.7-1.6L8 1zm6 9l.9 2.1L17 13l-2.1.9L14 16l-.9-2.1L11 13l2.1-.9L14 10z" fill="{BUTTER}"/>'
        f"</g>"
    )
    lrn_txt = fonts.truncate("bricolage-500", "Learning: " + cfg["learning"], 15.5, 730)
    c.add(c.text(rx + 26, lrn_y, lrn_txt, font_key="bricolage-500", size=15.5, fill=TEXT_MUTED))

    # Bottom stat pills (Followers, Stars, Repos, Yearly Contributions)
    yearly_contribs = gh["streaks"]["total"]
    pills = [
        ("FOLLOWERS", str(gh["followers"]), BLUSH),
        ("STARS", str(gh["stars"]), BUTTER),
        ("REPOS", str(gh["repos"]), SAGE),
        ("YEARLY CONTRIBS", str(yearly_contribs), TANGERINE),
    ]
    px_cur = rx
    py_box = 342.0
    pill_w = 178.0
    gap = 14.0
    for label, val, accent in pills:
        c.add(f'<rect x="{px_cur:.1f}" y="{py_box:.1f}" width="{pill_w:.1f}" height="64" rx="12" fill="{BG_ELEVATED}" stroke="{BORDER}"/>')
        c.add(f'<rect x="{px_cur:.1f}" y="{py_box + 12:.1f}" width="3.5" height="40" rx="1.75" fill="{accent}"/>')
        c.add(c.text(px_cur + 16, py_box + 23, label, font_key="mono-400", size=10.5, fill=TEXT_MUTED))
        c.add(c.text(px_cur + 16, py_box + 51, val, font_key="bricolage-800", size=24, fill=TEXT_MAIN))
        px_cur += pill_w + gap

    if gh["is_sample"]:
        badge_txt = "SAMPLE TELEMETRY"
        bw = fonts.measure("mono-400", badge_txt, 10) + 18
        c.add(f'<rect x="{1244 - bw:.1f}" y="22" width="{bw:.1f}" height="22" rx="11" fill="{BG_SURFACE}" stroke="{BORDER}"/>')
        c.add(c.text(1244 - bw / 2.0, 36.5, badge_txt, font_key="mono-400", size=10, fill=BUTTER, anchor="middle"))

    return c.render()


# ---------------------------------------------------------------------------
# CARD 2: About as a chat app (8 alternating bubbles + bouncing 3-dot typing)
# ---------------------------------------------------------------------------
def render_about_chat(cfg: dict[str, Any], fonts: FontKit, avatar_uri: str, static: bool) -> str:
    c = CardCanvas(1280, 548, fonts, static=static)
    draw_card_frame(c)

    # Top header bar
    c.add_def('<clipPath id="mini-av-clip"><circle cx="48" cy="36" r="18"/></clipPath>')
    c.add(f'<path d="M1 19 Q1 1 19 1 H1261 Q1279 1 1279 19 V70 H1 Z" fill="{BG_ELEVATED}"/>')
    c.add(f'<line x1="1" y1="70" x2="1279" y2="70" stroke="{BORDER}" stroke-width="1"/>')
    c.add(f'<circle cx="48" cy="36" r="19" fill="{BG_SURFACE}" stroke="{TANGERINE}" stroke-width="1.5"/>')
    c.add(f'<image href="{avatar_uri}" x="30" y="18" width="36" height="36" clip-path="url(#mini-av-clip)"/>')
    c.add(f'<circle cx="62" cy="49" r="5" fill="{SAGE}" stroke="{BG_ELEVATED}" stroke-width="2"/>')
    c.add(c.text(80, 33, cfg["name"], font_key="bricolage-700", size=17, fill=TEXT_MAIN))
    c.add(c.text(80, 53, "online · usually replies in a commit", font_key="mono-400", size=12, fill=SAGE))
    c.add(c.text(1240, 41, "ABOUT // CHAT", font_key="mono-400", size=12, fill=TEXT_MUTED, anchor="end"))

    if not static:
        c.add_css(
            "@keyframes dotBounce { 0%, 60%, 100% { transform: translateY(0px); opacity: 0.45; } "
            "30% { transform: translateY(-4px); opacity: 1; } } "
            ".tdot-1 { animation: dotBounce 0.9s ease-in-out infinite; } "
            ".tdot-2 { animation: dotBounce 0.9s ease-in-out 0.15s infinite; } "
            ".tdot-3 { animation: dotBounce 0.9s ease-in-out 0.3s infinite; }"
        )

    bubbles = cfg["chat_bubbles"][:8]
    y_cur = 92.0
    row_step = 55.0

    for i, b in enumerate(bubbles):
        is_right = b["side"] == "right"
        txt = b["text"]
        tw = fonts.measure("bricolage-500", txt, 15.5)
        bw = min(980.0, tw + 38.0)
        bh = 40.0
        bx = (1240.0 - bw) if is_right else 40.0
        fill = TANGERINE if is_right else BG_SURFACE
        stroke = TANGERINE if is_right else BORDER
        tfill = BG_DARK if is_right else TEXT_MAIN

        # Typing indicator position (same side)
        typ_w = 62.0
        typ_x = (1240.0 - typ_w) if is_right else 40.0
        dot_col = BG_DARK if is_right else TEXT_MUTED

        if not static:
            # 22s loop: each of 8 messages gets a 2.1s step across 0%..76%, hold till 93%, fade out 93%..100%
            t_typ_on = i * 9.5 + 0.5
            t_typ_off = t_typ_on + 4.2
            t_msg_on = t_typ_off + 0.3
            c.add_css(
                f"@keyframes typ{i} {{ "
                f"0%, {max(0, t_typ_on - 0.5):.1f}% {{ opacity: 0; transform: translateY(4px); }} "
                f"{t_typ_on:.1f}%, {t_typ_off:.1f}% {{ opacity: 1; transform: translateY(0px); }} "
                f"{t_msg_on:.1f}%, 100% {{ opacity: 0; transform: translateY(-2px); }} "
                f"}} "
                f"@keyframes msg{i} {{ "
                f"0%, {t_typ_off:.1f}% {{ opacity: 0; transform: translateY(8px) scale(0.97); }} "
                f"{t_msg_on + 1.5:.1f}%, 92% {{ opacity: 1; transform: translateY(0px) scale(1); }} "
                f"97%, 100% {{ opacity: 0; transform: translateY(-4px) scale(0.98); }} "
                f"}} "
                f".chat-typ-{i} {{ transform-box: fill-box; transform-origin: center; animation: typ{i} 22s ease-out infinite; }} "
                f".chat-msg-{i} {{ transform-box: fill-box; transform-origin: center; animation: msg{i} 22s cubic-bezier(.2,.8,.2,1) infinite; }}"
            )
            c.add(f'<g class="chat-typ-{i} rm-hide">')
            c.add(f'<rect x="{typ_x:.1f}" y="{y_cur + 2:.1f}" width="{typ_w:.1f}" height="34" rx="17" fill="{fill}" stroke="{stroke}"/>')
            for d_i, dx_off in enumerate([19, 31, 43]):
                c.add(f'<circle cx="{typ_x + dx_off:.1f}" cy="{y_cur + 19:.1f}" r="3.2" fill="{dot_col}" class="tdot-{d_i + 1}"/>')
            c.add("</g>")

        c.add(f'<g class="chat-msg-{i} rm-show">')
        c.add(f'<rect x="{bx:.1f}" y="{y_cur:.1f}" width="{bw:.1f}" height="{bh:.1f}" rx="18" fill="{fill}" stroke="{stroke}"/>')
        c.add(c.text(bx + 19, y_cur + 25, txt, font_key="bricolage-500", size=15.5, fill=tfill))
        c.add("</g>")
        y_cur += row_step

    return c.render()


# ---------------------------------------------------------------------------
# CARD 3: Tech Stack (36 tools on 3 tilted 3D rings with glossy cream balls)
# ---------------------------------------------------------------------------
def render_tech_stack(cfg: dict[str, Any], icons: dict[str, Any], fonts: FontKit, static: bool) -> str:
    c = CardCanvas(1280, 470, fonts, static=static)
    draw_card_frame(c)

    c.add(c.text(36, 46, "TECH STACK", font_key="bricolage-800", size=24, fill=TEXT_MAIN))
    c.add(c.text(36, 70, "36 tools across 3 tilted orbital rings", font_key="mono-400", size=12.5, fill=TEXT_MUTED))

    # Glossy cream 3D sphere gradient + shadow + specular highlight
    c.add_def(
        '<radialGradient id="cream-ball" cx="35%" cy="30%" r="68%">'
        '<stop offset="0%" stop-color="#FFFFFF"/>'
        '<stop offset="48%" stop-color="#F6F0E6"/>'
        '<stop offset="82%" stop-color="#D6CEC0"/>'
        '<stop offset="100%" stop-color="#B7AD9E"/>'
        "</radialGradient>"
    )
    c.add_def(
        '<radialGradient id="ball-shadow" cx="50%" cy="50%" r="50%">'
        '<stop offset="0%" stop-color="#000000" stop-opacity="0.55"/>'
        '<stop offset="100%" stop-color="#000000" stop-opacity="0"/>'
        "</radialGradient>"
    )

    ring_centers = [(222.0, 276.0, -14.0, 1), (640.0, 276.0, 12.0, -1), (1058.0, 276.0, -14.0, 1)]
    rx, ry = 162.0, 62.0
    n_steps = 36

    for r_idx, ring in enumerate(cfg["tech_rings"][:3]):
        cx, cy, tilt_deg, direction = ring_centers[r_idx]
        tilt = math.radians(tilt_deg)
        r_color = ring["color"]
        items = ring["items"][:12]

        # Ring title in small coloured mono text above each ring
        c.add(c.text(cx, 126, ring["title"], font_key="mono-400", size=12.5, fill=r_color, anchor="middle"))
        c.add(f'<line x1="{cx - 42:.1f}" y1="136" x2="{cx + 42:.1f}" y2="136" stroke="{r_color}" stroke-width="2" stroke-opacity="0.65"/>')

        # Compute full 36-step orbital trajectory
        cos_t, sin_t = math.cos(tilt), math.sin(tilt)

        def orbit_pt(theta: float) -> tuple[float, float, float]:
            ex = rx * math.cos(theta)
            ey = ry * math.sin(theta)
            px = cx + ex * cos_t - ey * sin_t
            py = cy + ex * sin_t + ey * cos_t
            depth = math.sin(theta)  # -1 = back, +1 = front
            return px, py, depth

        # Back half ellipse path (theta from pi to 2*pi)
        back_pts = [orbit_pt(math.pi + (math.pi * k / 24.0)) for k in range(25)]
        back_d = "M " + " L ".join(f"{p[0]:.1f} {p[1]:.1f}" for p in back_pts)
        front_pts = [orbit_pt(math.pi * k / 24.0) for k in range(25)]
        front_d = "M " + " L ".join(f"{p[0]:.1f} {p[1]:.1f}" for p in front_pts)

        # Back ring arc
        c.add(f'<path d="{back_d}" fill="none" stroke="{r_color}" stroke-opacity="0.22" stroke-width="2"/>')

        def draw_ball_at(slug: str, layer_front: bool, item_idx: int) -> None:
            phase = item_idx * (2 * math.pi / 12.0)
            if static:
                px, py, depth = orbit_pt(phase)
                if (depth >= 0) != layer_front:
                    return
                sc = 0.72 + 0.42 * ((depth + 1) / 2.0)
                op = 0.48 + 0.52 * ((depth + 1) / 2.0)
                c.add(f'<g transform="translate({px:.1f},{py:.1f}) scale({sc:.3f})" opacity="{op:.2f}">')
                c.add('<ellipse cx="0" cy="24" rx="18" ry="6" fill="url(#ball-shadow)"/>')
                c.add('<circle cx="0" cy="0" r="22" fill="url(#cream-ball)" stroke="#E4DDD0" stroke-width="0.8"/>')
                c.add('<ellipse cx="-7" cy="-9" rx="7" ry="4" transform="rotate(-25 -7 -9)" fill="#FFFFFF" fill-opacity="0.72"/>')
                c.add(icon_group(icons, slug, 0, 0, 22))
                c.add("</g>")
                return

            # SMIL animation keyframes around all 36 steps
            trans_vals: list[str] = []
            scale_vals: list[str] = []
            op_vals: list[str] = []
            key_times: list[str] = []
            for s in range(n_steps + 1):
                frac = s / n_steps
                theta = phase + direction * frac * 2 * math.pi
                px, py, depth = orbit_pt(theta)
                norm_d = (depth + 1.0) / 2.0  # 0 at back, 1 at front
                sc = 0.68 + 0.48 * norm_d
                # Front layer draws when depth >= 0; back layer draws when depth < 0
                in_layer = (depth >= 0.0) if layer_front else (depth < 0.0)
                op = (0.45 + 0.55 * norm_d) if in_layer else 0.0
                trans_vals.append(f"{px:.1f} {py:.1f}")
                scale_vals.append(f"{sc:.3f}")
                op_vals.append(f"{op:.2f}")
                key_times.append(f"{frac:.4f}")

            dur = 18 if r_idx != 1 else 15
            kt = ";".join(key_times)
            tv = ";".join(trans_vals)
            sv = ";".join(scale_vals)
            ov = ";".join(op_vals)
            c.add("<g>")
            c.add(
                f'<animateTransform attributeName="transform" type="translate" '
                f'values="{tv}" keyTimes="{kt}" dur="{dur}s" repeatCount="indefinite"/>'
            )
            c.add(
                f'<animateTransform attributeName="transform" type="scale" additive="sum" '
                f'values="{sv}" keyTimes="{kt}" dur="{dur}s" repeatCount="indefinite"/>'
            )
            c.add(f'<animate attributeName="opacity" values="{ov}" keyTimes="{kt}" calcMode="discrete" dur="{dur}s" repeatCount="indefinite"/>')
            c.add('<ellipse cx="0" cy="24" rx="18" ry="6" fill="url(#ball-shadow)"/>')
            c.add('<circle cx="0" cy="0" r="22" fill="url(#cream-ball)" stroke="#E4DDD0" stroke-width="0.8"/>')
            c.add('<ellipse cx="-7" cy="-9" rx="7" ry="4" transform="rotate(-25 -7 -9)" fill="#FFFFFF" fill-opacity="0.75"/>')
            c.add(icon_group(icons, slug, 0, 0, 22))
            c.add("</g>")

        # 1) Back-half balls
        for idx, slug in enumerate(items):
            draw_ball_at(slug, layer_front=False, item_idx=idx)

        # 2) Center 3D hub + front ring arc (separates back half from front half!)
        c.add(f'<ellipse cx="{cx:.1f}" cy="{cy:.1f}" rx="46" ry="24" fill="{BG_ELEVATED}" stroke="{r_color}" stroke-opacity="0.45" stroke-width="1.5"/>')
        c.add(c.text(cx, cy + 5, f"12 tools", font_key="mono-400", size=11, fill=TEXT_MUTED, anchor="middle"))
        c.add(f'<path d="{front_d}" fill="none" stroke="{r_color}" stroke-opacity="0.75" stroke-width="2.4"/>')

        # 3) Front-half balls
        for idx, slug in enumerate(items):
            draw_ball_at(slug, layer_front=True, item_idx=idx)

    # Bottom caption pill
    c.add(c.text(640, 442, "Hover-free pure SMIL Z-depth projection · clockwise / counter-clockwise orbital planes", font_key="mono-400", size=11.5, fill=TEXT_MUTED, anchor="middle"))
    return c.render()


# ---------------------------------------------------------------------------
# CARD 4a: GitHub Stats (Isometric 3D bars + flipping gold 3D rank coin)
# ---------------------------------------------------------------------------
def compute_rank(gh: dict[str, Any]) -> str:
    score = (
        gh["commits"] * 0.45
        + gh["prs"] * 3.5
        + gh["stars"] * 4.0
        + gh["repos"] * 5.0
        + gh["followers"] * 3.0
        + gh["issues"] * 1.5
    )
    if score >= 900:
        return "S"
    if score >= 600:
        return "A+"
    if score >= 350:
        return "A"
    if score >= 200:
        return "A-"
    if score >= 100:
        return "B+"
    return "B"


def render_stats_half(gh: dict[str, Any], fonts: FontKit, static: bool) -> str:
    c = CardCanvas(630, 360, fonts, static=static)
    draw_card_frame(c)

    c.add(c.text(28, 42, "GITHUB STATS", font_key="bricolage-800", size=21, fill=TEXT_MAIN))
    sub = "SAMPLE PREVIEW" if gh["is_sample"] else f"@{gh['username']}"
    c.add(c.text(28, 63, sub, font_key="mono-400", size=11.5, fill=BUTTER if gh["is_sample"] else TEXT_MUTED))

    # Isometric floor grid
    floor_y = 294.0
    c.add(f'<polygon points="36,{floor_y} 388,{floor_y} 418,{floor_y - 26} 66,{floor_y - 26}" fill="{BG_ELEVATED}" stroke="{BORDER}"/>')

    metrics = [
        ("Commits", gh["commits"], TANGERINE),
        ("PRs", gh["prs"], BUTTER),
        ("Issues", gh["issues"], BLUSH),
        ("Stars", gh["stars"], SAGE),
        ("Contribs", gh["streaks"]["total"], "#EAE2D6"),
    ]
    max_log = max(math.log10(max(1, v) + 1) for _, v, _ in metrics) or 1.0
    max_h = 165.0

    if not static:
        c.add_css(
            "@keyframes barRise { 0% { transform: scaleY(0.04); opacity: 0.3; } 100% { transform: scaleY(1); opacity: 1; } } "
            "@keyframes valPop { 0%, 65% { opacity: 0; transform: translateY(8px); } 100% { opacity: 1; transform: translateY(0px); } } "
            "@keyframes coinFlip { "
            "0%, 72% { transform: scaleX(1); } "
            "82% { transform: scaleX(0.08); } "
            "92%, 100% { transform: scaleX(1); } "
            "}"
        )

    bar_w = 34.0
    iso_dx = 14.0
    iso_dy = -10.0

    for i, (label, val, col) in enumerate(metrics):
        bx = 60.0 + i * 68.0
        bh = max(24.0, (math.log10(max(1, val) + 1) / max_log) * max_h)
        top_y = floor_y - 10.0 - bh
        base_y = floor_y - 10.0
        col_top = blend_hex(col, "#FFFFFF", 0.22)
        col_side = shade_hex(col, 0.68)

        delay = i * 0.14
        if not static:
            c.add_css(
                f".stat-bar-{i} {{ transform-origin: {bx + bar_w / 2:.1f}px {base_y:.1f}px; "
                f"animation: barRise 1.1s cubic-bezier(.22,1,.36,1) {delay:.2f}s both; }} "
                f".stat-val-{i} {{ animation: valPop 1.3s ease-out {delay:.2f}s both; }}"
            )
        c.add(f'<g class="stat-bar-{i} rm-show">')
        # Front face
        c.add(f'<rect x="{bx:.1f}" y="{top_y:.1f}" width="{bar_w:.1f}" height="{bh:.1f}" fill="{col}"/>')
        # Right extruded face
        c.add(
            f'<polygon points="{bx + bar_w:.1f},{top_y:.1f} {bx + bar_w + iso_dx:.1f},{top_y + iso_dy:.1f} '
            f'{bx + bar_w + iso_dx:.1f},{base_y + iso_dy:.1f} {bx + bar_w:.1f},{base_y:.1f}" fill="{col_side}"/>'
        )
        # Top cap
        c.add(
            f'<polygon points="{bx:.1f},{top_y:.1f} {bx + iso_dx:.1f},{top_y + iso_dy:.1f} '
            f'{bx + bar_w + iso_dx:.1f},{top_y + iso_dy:.1f} {bx + bar_w:.1f},{top_y:.1f}" fill="{col_top}"/>'
        )
        c.add("</g>")
        # Popping value on top
        c.add(f'<g class="stat-val-{i} rm-show">')
        c.add(c.text(bx + bar_w / 2.0 + 4, top_y - 16, str(val), font_key="mono-400", size=12.5, fill=TEXT_MAIN, anchor="middle"))
        c.add("</g>")
        # Floor label
        c.add(c.text(bx + bar_w / 2.0, floor_y + 24, label, font_key="mono-400", size=11, fill=TEXT_MUTED, anchor="middle"))

    # Gold 3D rank coin on the right
    rank = compute_rank(gh)
    coin_cx, coin_cy = 522.0, 188.0
    c.add_def(
        '<linearGradient id="coin-gold" x1="0%" y1="0%" x2="100%" y2="100%">'
        '<stop offset="0%" stop-color="#FFF2B2"/>'
        '<stop offset="45%" stop-color="#FFD45C"/>'
        '<stop offset="85%" stop-color="#D99422"/>'
        '<stop offset="100%" stop-color="#9A6210"/>'
        "</linearGradient>"
    )
    c.add_def(
        '<radialGradient id="coin-face" cx="35%" cy="30%" r="70%">'
        '<stop offset="0%" stop-color="#FFE699"/>'
        '<stop offset="65%" stop-color="#F5B83D"/>'
        '<stop offset="100%" stop-color="#B87614"/>'
        "</radialGradient>"
    )
    if not static:
        c.add_css(f".rank-coin {{ transform-origin: {coin_cx}px {coin_cy}px; animation: coinFlip 6s ease-in-out infinite; }}")

    c.add(f'<ellipse cx="{coin_cx}" cy="{coin_cy + 88}" rx="48" ry="11" fill="#000000" fill-opacity="0.45"/>')
    c.add('<g class="rank-coin">')
    # 3D rim thickness illusion
    c.add(f'<circle cx="{coin_cx + 5}" cy="{coin_cy + 2}" r="66" fill="#8C580C"/>')
    c.add(f'<circle cx="{coin_cx}" cy="{coin_cy}" r="66" fill="url(#coin-gold)" stroke="#FFF0B8" stroke-width="1.5"/>')
    c.add(f'<circle cx="{coin_cx}" cy="{coin_cy}" r="54" fill="url(#coin-face)" stroke="#9A6210" stroke-width="2" stroke-dasharray="6 3"/>')
    c.add(c.text(coin_cx, coin_cy + 16, rank, font_key="bricolage-800", size=48, fill="#2A1A03", anchor="middle"))
    c.add("</g>")
    c.add(c.text(coin_cx, 298, "OVERALL RANK", font_key="mono-400", size=11, fill=BUTTER, anchor="middle"))

    return c.render()


# ---------------------------------------------------------------------------
# CARD 4b: Most Used Languages (Tilted 3D donut with extruded front walls)
# ---------------------------------------------------------------------------
def render_languages_half(gh: dict[str, Any], fonts: FontKit, static: bool) -> str:
    c = CardCanvas(630, 360, fonts, static=static)
    draw_card_frame(c)

    c.add(c.text(28, 42, "MOST USED LANGUAGES", font_key="bricolage-800", size=21, fill=TEXT_MAIN))
    sub = "SAMPLE BREAKDOWN" if gh["is_sample"] else "BY REPO BYTES"
    c.add(c.text(28, 63, sub, font_key="mono-400", size=11.5, fill=BUTTER if gh["is_sample"] else TEXT_MUTED))

    langs = gh["languages"][:5]
    cx, cy = 185.0, 202.0
    rx_o, ry_o = 126.0, 78.0
    rx_i, ry_i = 64.0, 40.0
    depth_h = 24.0

    if not static:
        c.add_css(
            "@keyframes sliceDrop { 0% { opacity: 0; transform: translateY(-28px); } 100% { opacity: 1; transform: translateY(0px); } } "
            "@keyframes topLift { 0%, 25% { transform: translateY(0px); } 50%, 75% { transform: translateY(-11px); } 100% { transform: translateY(0px); } }"
        )

    def arc_ring_path(a0: float, a1: float, y_off: float = 0.0) -> str:
        x0o, y0o = cx + rx_o * math.cos(a0), cy + y_off + ry_o * math.sin(a0)
        x1o, y1o = cx + rx_o * math.cos(a1), cy + y_off + ry_o * math.sin(a1)
        x1i, y1i = cx + rx_i * math.cos(a1), cy + y_off + ry_i * math.sin(a1)
        x0i, y0i = cx + rx_i * math.cos(a0), cy + y_off + ry_i * math.sin(a0)
        large = 1 if (a1 - a0) > math.pi else 0
        return (
            f"M {x0o:.2f} {y0o:.2f} A {rx_o} {ry_o} 0 {large} 1 {x1o:.2f} {y1o:.2f} "
            f"L {x1i:.2f} {y1i:.2f} A {rx_i} {ry_i} 0 {large} 0 {x0i:.2f} {y0i:.2f} Z"
        )

    def outer_wall_path(a0: float, a1: float) -> str:
        x0, y0 = cx + rx_o * math.cos(a0), cy + ry_o * math.sin(a0)
        x1, y1 = cx + rx_o * math.cos(a1), cy + ry_o * math.sin(a1)
        large = 1 if (a1 - a0) > math.pi else 0
        return (
            f"M {x0:.2f} {y0:.2f} A {rx_o} {ry_o} 0 {large} 1 {x1:.2f} {y1:.2f} "
            f"L {x1:.2f} {y1 + depth_h:.2f} A {rx_o} {ry_o} 0 {large} 0 {x0:.2f} {y0 + depth_h:.2f} Z"
        )

    def inner_wall_path(a0: float, a1: float) -> str:
        x0, y0 = cx + rx_i * math.cos(a0), cy + ry_i * math.sin(a0)
        x1, y1 = cx + rx_i * math.cos(a1), cy + ry_i * math.sin(a1)
        large = 1 if (a1 - a0) > math.pi else 0
        return (
            f"M {x0:.2f} {y0:.2f} A {rx_i} {ry_i} 0 {large} 1 {x1:.2f} {y1:.2f} "
            f"L {x1:.2f} {y1 + depth_h:.2f} A {rx_i} {ry_i} 0 {large} 0 {x0:.2f} {y0 + depth_h:.2f} Z"
        )

    # Start angles at -pi/2 and assign each slice
    angle_cur = -math.pi / 2.0
    slices: list[dict[str, Any]] = []
    total_pct = sum(l["pct"] for l in langs) or 100.0
    for idx, l in enumerate(langs):
        span = (l["pct"] / total_pct) * 2 * math.pi
        slices.append({"idx": idx, "a0": angle_cur, "a1": angle_cur + span, "lang": l})
        angle_cur += span

    # Drop shadow beneath tilted 3D donut
    c.add(f'<ellipse cx="{cx}" cy="{cy + depth_h + 18}" rx="{rx_o + 6}" ry="{ry_o + 4}" fill="#000000" fill-opacity="0.45"/>')

    # Draw slices back-to-front (top half first, bottom/front half second; top language #0 lifts!)
    def sort_key(s: dict[str, Any]) -> float:
        mid = (s["a0"] + s["a1"]) / 2.0
        return math.sin(mid)

    for s in sorted(slices, key=sort_key):
        idx = s["idx"]
        a0, a1 = s["a0"], s["a1"]
        col = s["lang"]["color"]
        wall_col = shade_hex(col, 0.58)
        top_col = blend_hex(col, "#FFFFFF", 0.08)

        cls_name = f"lang-slice-{idx}"
        if not static:
            if idx == 0:
                c.add_css(f".{cls_name} {{ animation: sliceDrop 0.8s ease-out both, topLift 4.5s ease-in-out 1s infinite; }}")
            else:
                c.add_css(f".{cls_name} {{ animation: sliceDrop 0.8s ease-out {idx * 0.14:.2f}s both; }}")

        c.add(f'<g class="{cls_name} rm-show">')
        # Extruded outer front wall (sin(a) > 0) and inner back wall (sin(a) < 0)
        seg_n = 28
        for k in range(seg_n):
            sa = a0 + (a1 - a0) * k / seg_n
            sb = a0 + (a1 - a0) * (k + 1) / seg_n
            sm = (sa + sb) / 2.0
            if math.sin(sm) < 0.02:
                c.add(f'<path d="{inner_wall_path(sa, sb)}" fill="{shade_hex(col, 0.45)}"/>')
            if math.sin(sm) > -0.02:
                c.add(f'<path d="{outer_wall_path(sa, sb)}" fill="{wall_col}"/>')
        # Top donut ring face
        c.add(f'<path d="{arc_ring_path(a0, a1)}" fill="{top_col}" stroke="{BG_DARK}" stroke-width="1.5"/>')
        c.add("</g>")

    # Percentage legend on the right
    lx = 348.0
    ly = 104.0
    for idx, l in enumerate(langs):
        row_y = ly + idx * 46.0
        c.add(f'<rect x="{lx:.1f}" y="{row_y:.1f}" width="252" height="36" rx="10" fill="{BG_ELEVATED}" stroke="{BORDER}"/>')
        c.add(f'<circle cx="{lx + 16:.1f}" cy="{row_y + 18:.1f}" r="5.5" fill="{l["color"]}"/>')
        c.add(c.text(lx + 30, row_y + 22, l["name"], font_key="bricolage-700", size=14, fill=TEXT_MAIN))
        c.add(c.text(lx + 236, row_y + 22, f"{l['pct']:.1f}%", font_key="mono-400", size=13, fill=l["color"], anchor="end"))

    return c.render()


# ---------------------------------------------------------------------------
# CARD 5: Streak Card (Total, Current Streak w/ animated flame + ring, Longest)
# ---------------------------------------------------------------------------
def render_streak(gh: dict[str, Any], fonts: FontKit, static: bool) -> str:
    c = CardCanvas(1280, 226, fonts, static=static)
    draw_card_frame(c)

    st = gh["streaks"]
    # Vertical dividers
    c.add(f'<line x1="426" y1="30" x2="426" y2="196" stroke="{BORDER}" stroke-width="1.5"/>')
    c.add(f'<line x1="854" y1="30" x2="854" y2="196" stroke="{BORDER}" stroke-width="1.5"/>')

    # Column 1: Total Contributions
    c.add(c.text(213, 56, "TOTAL CONTRIBUTIONS", font_key="mono-400", size=12, fill=TEXT_MUTED, anchor="middle"))
    c.add(c.text(213, 128, str(st["total"]), font_key="bricolage-800", size=58, fill=TEXT_MAIN, anchor="middle"))
    c.add(c.text(213, 174, st["total_range"], font_key="mono-400", size=12, fill=BUTTER, anchor="middle"))

    # Column 2: Current Streak with progress ring + animated flame
    cx, cy = 640.0, 96.0
    ring_r = 52.0
    circ = 2 * math.pi * ring_r
    pct = min(1.0, max(0.18, st["current"] / max(1, st["longest"])))
    dash_val = circ * pct

    if not static:
        c.add_css(
            "@keyframes flameSway { 0%, 100% { transform: scaleY(1) skewX(0deg); } "
            "33% { transform: scaleY(1.08) skewX(-3deg); } 66% { transform: scaleY(0.95) skewX(3deg); } } "
            ".flame-body { transform-origin: 640px 58px; animation: flameSway 1.5s ease-in-out infinite; } "
            "@keyframes ringDraw { from { stroke-dashoffset: 326.7; } to { stroke-dashoffset: " + f"{circ - dash_val:.1f}" + "; } } "
            ".streak-arc { animation: ringDraw 1.4s ease-out both; }"
        )

    c.add(f'<circle cx="{cx}" cy="{cy}" r="{ring_r}" fill="none" stroke="{BG_SURFACE}" stroke-width="6"/>')
    c.add(
        f'<circle cx="{cx}" cy="{cy}" r="{ring_r}" fill="none" stroke="{TANGERINE}" stroke-width="6" '
        f'stroke-linecap="round" stroke-dasharray="{circ:.1f}" stroke-dashoffset="{circ - dash_val:.1f}" '
        f'transform="rotate(-90 {cx} {cy})" class="streak-arc"/>'
    )
    # Animated flame sitting cleanly at top of ring
    c.add(f'<circle cx="{cx}" cy="44" r="14" fill="{BG_DARK}"/>')
    c.add('<g class="flame-body">')
    c.add(f'<path d="M640 24c4 6 10 10 10 17a10 10 0 1 1-20 0c0-5 3-9 6-13 1 3 3 4 4-4z" fill="{TANGERINE}"/>')
    c.add(f'<path d="M640 31c2.5 4 5.5 6.5 5.5 10.5a5.5 5.5 0 1 1-11 0c0-3 2-5.5 3.5-8 .5 2 1.5 2 2-2.5z" fill="{BUTTER}"/>')
    c.add("</g>")
    c.add(c.text(cx, 112, str(st["current"]), font_key="bricolage-800", size=44, fill=TANGERINE, anchor="middle"))
    c.add(c.text(cx, 174, "CURRENT STREAK", font_key="mono-400", size=12, fill=TANGERINE, anchor="middle"))
    c.add(c.text(cx, 196, st["current_range"], font_key="mono-400", size=11.5, fill=TEXT_MUTED, anchor="middle"))

    # Column 3: Longest Streak
    c.add(c.text(1067, 56, "LONGEST STREAK", font_key="mono-400", size=12, fill=TEXT_MUTED, anchor="middle"))
    c.add(c.text(1067, 128, str(st["longest"]), font_key="bricolage-800", size=58, fill=SAGE, anchor="middle"))
    c.add(c.text(1067, 174, st["longest_range"], font_key="mono-400", size=12, fill=SAGE, anchor="middle"))

    return c.render()


# ---------------------------------------------------------------------------
# CARD 6: Contribution Tetris (53x7 grid, gantry crane, light mask, tooltip)
# ---------------------------------------------------------------------------
def render_tetris(gh: dict[str, Any], fonts: FontKit, static: bool) -> str:
    c = CardCanvas(1280, 382, fonts, static=static)
    draw_card_frame(c)

    c.add(c.text(36, 42, "CONTRIBUTION TETRIS", font_key="bricolage-800", size=22, fill=TEXT_MAIN))
    c.add(c.text(36, 64, "53-week gantry builder · real contribution calendar", font_key="mono-400", size=12, fill=TEXT_MUTED))

    weeks = gh["weeks"]
    max_cnt = max((d["count"] for col in weeks for d in col), default=1) or 1
    busiest = gh["streaks"]["busiest"]

    grid_x = 88.0
    grid_y = 142.0
    pitch = 21.0
    cell_sz = 16.5

    # Weekday labels
    for row_idx, lbl in [(1, "Mon"), (3, "Wed"), (5, "Fri")]:
        c.add(c.text(72, grid_y + row_idx * pitch + 13, lbl, font_key="mono-400", size=11, fill=TEXT_MUTED, anchor="end"))

    # Month labels above grid
    last_month = ""
    for ci, col in enumerate(weeks):
        if not col:
            continue
        m_name = dt.date.fromisoformat(col[0]["date"]).strftime("%b")
        if m_name != last_month and (ci == 0 or ci > 1):
            c.add(c.text(grid_x + ci * pitch, grid_y - 12, m_name, font_key="mono-400", size=11, fill=TEXT_MUTED))
            last_month = m_name

    # Gantry crane rail above grid
    rail_y = 84.0
    end_x = grid_x + (len(weeks) - 1) * pitch + cell_sz / 2.0
    c.add(f'<rect x="{grid_x - 8:.1f}" y="{rail_y:.1f}" width="{end_x - grid_x + 24:.1f}" height="5" rx="2.5" fill="{BORDER}"/>')

    if not static:
        # 16s loop: 0..64% drops 53 cols, 64..84% hold + sweep, 84..94% swell & clear, 94..100% reset
        c.add_css(
            f"@keyframes craneRide {{ "
            f"0% {{ transform: translateX({grid_x:.1f}px); opacity: 1; }} "
            f"64% {{ transform: translateX({end_x:.1f}px); opacity: 1; }} "
            f"72%, 94% {{ transform: translateX({end_x:.1f}px); opacity: 0.35; }} "
            f"100% {{ transform: translateX({grid_x:.1f}px); opacity: 1; }} "
            f"}} "
            f".crane-trolley {{ animation: craneRide 16s linear infinite; }} "
            f"@keyframes sweepMask {{ "
            f"0%, 64% {{ transform: translateX(-180px); opacity: 0; }} "
            f"67% {{ opacity: 1; }} "
            f"82% {{ transform: translateX(1260px); opacity: 1; }} "
            f"85%, 100% {{ transform: translateX(1260px); opacity: 0; }} "
            f"}} "
            f".tetris-sweep {{ animation: sweepMask 16s ease-in-out infinite; }} "
            f"@keyframes todayPulse {{ 0%, 100% {{ stroke-width: 1.8; stroke-opacity: 1; }} 50% {{ stroke-width: 3.2; stroke-opacity: 0.45; }} }} "
            f".today-cell {{ animation: todayPulse 1.6s ease-in-out infinite; }}"
        )

    # Light sweep mask over grid squares
    c.add_def(
        '<linearGradient id="sweep-beam" x1="0%" y1="0%" x2="100%" y2="0%">'
        '<stop offset="0%" stop-color="#FFFFFF" stop-opacity="0"/>'
        '<stop offset="50%" stop-color="#FFFFFF" stop-opacity="0.55"/>'
        '<stop offset="100%" stop-color="#FFFFFF" stop-opacity="0"/>'
        "</linearGradient>"
    )
    c.add_def('<mask id="tetris-cells-mask">')
    for ci, col in enumerate(weeks):
        for ri, d in enumerate(col):
            cx_i = grid_x + ci * pitch
            cy_i = grid_y + ri * pitch
            c.add_def(f'<rect x="{cx_i:.1f}" y="{cy_i:.1f}" width="{cell_sz}" height="{cell_sz}" rx="3.5" fill="#FFFFFF"/>')
    c.add_def("</mask>")

    # Draw 53x7 Tetris cells
    today_str = max(d["date"] for col in weeks for d in col)
    for ci, col in enumerate(weeks):
        # Staggered column drop across 0%..62% of 16s loop
        drop_start = (ci / max(1, len(weeks))) * 60.0
        drop_hit = drop_start + 3.2
        bounce_up = drop_start + 4.4
        settle = drop_start + 5.5
        if not static:
            c.add_css(
                f"@keyframes colDrop{ci} {{ "
                f"0%, {drop_start:.2f}% {{ opacity: 0; transform: translateY(-38px) scale(0.85); }} "
                f"{drop_hit:.2f}% {{ opacity: 1; transform: translateY(3px) scale(1.04); }} "
                f"{bounce_up:.2f}% {{ opacity: 1; transform: translateY(-2px) scale(0.98); }} "
                f"{settle:.2f}%, 84% {{ opacity: 1; transform: translateY(0px) scale(1); }} "
                f"89% {{ opacity: 0.9; transform: translateY(0px) scale(1.24); }} "
                f"94%, 100% {{ opacity: 0; transform: translateY(0px) scale(0.15); }} "
                f"}} "
                f".tcol-{ci} {{ transform-box: fill-box; transform-origin: center; animation: colDrop{ci} 16s ease-out infinite; }}"
            )
        c.add(f'<g class="tcol-{ci} rm-show">')
        for ri, d in enumerate(col):
            cx_i = grid_x + ci * pitch
            cy_i = grid_y + ri * pitch
            lvl = heat_level(d["count"], max_cnt)
            fill = HEAT[lvl]
            is_today = d["date"] == today_str
            stroke_attr = f' stroke="{TANGERINE}" stroke-width="2" class="today-cell"' if is_today else ""
            c.add(
                f'<rect x="{cx_i:.1f}" y="{cy_i:.1f}" width="{cell_sz}" height="{cell_sz}" '
                f'rx="3.5" fill="{fill}"{stroke_attr}/>'
            )
        c.add("</g>")

    # Light sweep passing through squares via mask
    if not static:
        c.add('<g mask="url(#tetris-cells-mask)">')
        c.add(f'<rect x="0" y="{grid_y - 10:.1f}" width="140" height="{7 * pitch + 20:.1f}" fill="url(#sweep-beam)" class="tetris-sweep rm-hide"/>')
        c.add("</g>")

    # Gantry crane (yellow trolley + cable + claw + held block)
    crane_x0 = 0.0 if not static else end_x
    c.add(f'<g transform="translate({crane_x0:.1f}, 0)" class="crane-trolley rm-hide">' if not static else f'<g transform="translate({end_x:.1f}, 0)">')
    c.add(f'<rect x="-15" y="{rail_y - 8:.1f}" width="30" height="12" rx="4" fill="{BUTTER}" stroke="{BG_DARK}" stroke-width="1"/>')
    c.add(f'<circle cx="-8" cy="{rail_y - 2:.1f}" r="2.2" fill="{BG_DARK}"/>')
    c.add(f'<circle cx="8" cy="{rail_y - 2:.1f}" r="2.2" fill="{BG_DARK}"/>')
    c.add(f'<line x1="0" y1="{rail_y + 4:.1f}" x2="0" y2="{rail_y + 20:.1f}" stroke="{TEXT_MUTED}" stroke-width="1.8"/>')
    c.add(f'<path d="M-7 {rail_y + 20:.1f} L0 {rail_y + 15:.1f} L7 {rail_y + 20:.1f} L5 {rail_y + 26:.1f} M-7 {rail_y + 20:.1f} L-5 {rail_y + 26:.1f}" fill="none" stroke="{BUTTER}" stroke-width="2" stroke-linecap="round"/>')
    c.add(f'<rect x="-6" y="{rail_y + 21:.1f}" width="12" height="12" rx="2.5" fill="{TANGERINE}"/>')
    c.add("</g>")

    # Busiest day tooltip (placed neatly above/left-right clamped inside card)
    b_col, b_row = busiest["col"], busiest["row"]
    bx = grid_x + b_col * pitch + cell_sz / 2.0
    by = grid_y + b_row * pitch
    tip_txt = f"Peak: {busiest['count']} on {busiest['date']}"
    tip_w = fonts.measure("mono-400", tip_txt, 11) + 20
    tip_x = max(grid_x, min(1240.0 - tip_w, bx - tip_w / 2.0))
    tip_y = max(38.0, by - 34.0) if b_row >= 2 else by + 26.0
    c.add(f'<rect x="{tip_x:.1f}" y="{tip_y:.1f}" width="{tip_w:.1f}" height="24" rx="7" fill="{BG_ELEVATED}" stroke="{TANGERINE}" stroke-width="1.2"/>')
    c.add(c.text(tip_x + tip_w / 2.0, tip_y + 16, tip_txt, font_key="mono-400", size=11, fill=TEXT_MAIN, anchor="middle"))

    # Bottom footer: summary + Less-to-More legend
    c.add(c.text(grid_x, 350, f"{gh['streaks']['total']} contributions in the last 53 weeks", font_key="mono-400", size=12, fill=TEXT_MUTED))
    leg_x = 1044.0
    c.add(c.text(leg_x - 10, 350, "Less", font_key="mono-400", size=11, fill=TEXT_MUTED, anchor="end"))
    for i, col in enumerate(HEAT):
        c.add(f'<rect x="{leg_x + i * 20:.1f}" y="337" width="14" height="14" rx="3" fill="{col}" stroke="{BORDER}" stroke-width="0.6"/>')
    c.add(c.text(leg_x + 6 * 20 + 6, 350, "More", font_key="mono-400", size=11, fill=TEXT_MUTED))

    return c.render()


# ---------------------------------------------------------------------------
# CARD 7: Contribution Activity (60-day 3D extruded ribbon + animateMotion dot)
# ---------------------------------------------------------------------------
def render_activity_ribbon(gh: dict[str, Any], fonts: FontKit, static: bool) -> str:
    c = CardCanvas(1280, 340, fonts, static=static)
    draw_card_frame(c)

    c.add(c.text(36, 42, "CONTRIBUTION ACTIVITY · 60D", font_key="bricolage-800", size=22, fill=TEXT_MAIN))
    c.add(c.text(36, 64, "3D extruded daily ridge with live momentum tracer", font_key="mono-400", size=12, fill=TEXT_MUTED))

    all_days = sorted([d for col in gh["weeks"] for d in col], key=lambda x: x["date"])[-60:]
    max_v = max((d["count"] for d in all_days), default=1) or 1

    # Isometric oblique projection parameters
    base_x0 = 76.0
    base_y0 = 282.0
    step_x = 17.6
    step_y = -0.55
    depth_dx = 44.0
    depth_dy = -34.0
    max_elev = 148.0

    c.add_def(
        '<linearGradient id="ribbon-front" x1="0%" y1="0%" x2="0%" y2="100%">'
        '<stop offset="0%" stop-color="#FF8A3D" stop-opacity="0.92"/>'
        '<stop offset="65%" stop-color="#FF9EB1" stop-opacity="0.48"/>'
        '<stop offset="100%" stop-color="#1C1E22" stop-opacity="0.20"/>'
        "</linearGradient>"
    )

    # Isometric floor grid
    floor_right_x = base_x0 + (len(all_days) - 1) * step_x
    floor_right_y = base_y0 + (len(all_days) - 1) * step_y
    c.add(
        f'<polygon points="{base_x0:.1f},{base_y0:.1f} {floor_right_x:.1f},{floor_right_y:.1f} '
        f'{floor_right_x + depth_dx:.1f},{floor_right_y + depth_dy:.1f} {base_x0 + depth_dx:.1f},{base_y0 + depth_dy:.1f}" '
        f'fill="{BG_ELEVATED}" stroke="{BORDER}"/>'
    )
    for g_i in range(1, 6):
        t = g_i / 6.0
        gx1 = base_x0 + depth_dx * t
        gy1 = base_y0 + depth_dy * t
        gx2 = floor_right_x + depth_dx * t
        gy2 = floor_right_y + depth_dy * t
        c.add(f'<line x1="{gx1:.1f}" y1="{gy1:.1f}" x2="{gx2:.1f}" y2="{gy2:.1f}" stroke="{BORDER}" stroke-opacity="0.55" stroke-width="0.8"/>')

    # Compute front and back ridge coordinates
    front_pts: list[tuple[float, float]] = []
    back_pts: list[tuple[float, float]] = []
    peak_idx = 0
    for i, d in enumerate(all_days):
        if d["count"] >= all_days[peak_idx]["count"]:
            peak_idx = i
        elev = (d["count"] / max_v) * max_elev
        fx = base_x0 + i * step_x
        fy = base_y0 + i * step_y - elev
        front_pts.append((fx, fy))
        back_pts.append((fx + depth_dx, fy + depth_dy))

    if not static:
        c.add_css(
            f"@keyframes ribbonRise {{ 0% {{ transform: scaleY(0.05); opacity: 0.2; }} 100% {{ transform: scaleY(1); opacity: 1; }} }} "
            f".ribbon-grp {{ transform-origin: 640px {base_y0:.1f}px; animation: ribbonRise 1.2s cubic-bezier(.2,.9,.3,1) both; }}"
        )

    c.add('<g class="ribbon-grp rm-show">')
    # Front extruded face polygon
    front_poly = " ".join(f"{p[0]:.1f},{p[1]:.1f}" for p in front_pts)
    front_poly += f" {floor_right_x:.1f},{floor_right_y:.1f} {base_x0:.1f},{base_y0:.1f}"
    c.add(f'<polygon points="{front_poly}" fill="url(#ribbon-front)"/>')

    # Roof quads shaded from butter (#FFD45C) to tangerine (#FF8A3D) by height
    for i in range(len(all_days) - 1):
        h_ratio = ((all_days[i]["count"] + all_days[i + 1]["count"]) / 2.0) / max_v
        qcol = blend_hex(TANGERINE, BUTTER, min(1.0, max(0.0, h_ratio)))
        p1, p2 = front_pts[i], front_pts[i + 1]
        b2, b1 = back_pts[i + 1], back_pts[i]
        c.add(
            f'<polygon points="{p1[0]:.1f},{p1[1]:.1f} {p2[0]:.1f},{p2[1]:.1f} '
            f'{b2[0]:.1f},{b2[1]:.1f} {b1[0]:.1f},{b1[1]:.1f}" fill="{qcol}" stroke="{qcol}" stroke-width="0.6"/>'
        )

    # Ridge highlight line
    ridge_d = "M " + " L ".join(f"{p[0]:.1f} {p[1]:.1f}" for p in front_pts)
    c.add(f'<path id="ridge-path" d="{ridge_d}" fill="none" stroke="#FFF4D6" stroke-width="2.2" stroke-linecap="round"/>')

    # Dot riding the ridge via animateMotion
    if not static:
        c.add('<g>')
        c.add('<circle cx="0" cy="0" r="10" fill="#FF8A3D" fill-opacity="0.35"/>')
        c.add('<circle cx="0" cy="0" r="5" fill="#FFFFFF" stroke="#FF8A3D" stroke-width="2.2"/>')
        c.add('<animateMotion dur="7s" repeatCount="indefinite"><mpath href="#ridge-path"/></animateMotion>')
        c.add('</g>')
    else:
        px_p, py_p = front_pts[peak_idx]
        c.add(f'<circle cx="{px_p:.1f}" cy="{py_p:.1f}" r="5.5" fill="#FFFFFF" stroke="{TANGERINE}" stroke-width="2.5"/>')
    c.add("</g>")

    # Peak tag above highest point
    pk = all_days[peak_idx]
    pk_x, pk_y = front_pts[peak_idx]
    pk_txt = f"Peak {pk['count']} · {pk['date']}"
    pk_w = fonts.measure("mono-400", pk_txt, 11.5) + 22
    tag_x = max(40.0, min(1240.0 - pk_w, pk_x - pk_w / 2.0))
    tag_y = max(38.0, pk_y - 44.0)
    c.add(f'<line x1="{pk_x:.1f}" y1="{pk_y:.1f}" x2="{pk_x:.1f}" y2="{tag_y + 24:.1f}" stroke="{BUTTER}" stroke-dasharray="3 3"/>')
    c.add(f'<rect x="{tag_x:.1f}" y="{tag_y:.1f}" width="{pk_w:.1f}" height="24" rx="12" fill="{BG_ELEVATED}" stroke="{BUTTER}"/>')
    c.add(c.text(tag_x + pk_w / 2.0, tag_y + 16, pk_txt, font_key="mono-400", size=11.5, fill=BUTTER, anchor="middle"))

    # Bottom x-axis dates
    c.add(c.text(base_x0, 314, all_days[0]["date"], font_key="mono-400", size=11, fill=TEXT_MUTED))
    c.add(c.text(base_x0 + len(all_days) * step_x / 2.0, 314, "60-day velocity", font_key="mono-400", size=11, fill=TEXT_MUTED, anchor="middle"))
    c.add(c.text(floor_right_x, 314, all_days[-1]["date"], font_key="mono-400", size=11, fill=TEXT_MUTED, anchor="end"))

    return c.render()


# ---------------------------------------------------------------------------
# CARD 8: Trophy Cabinet (7 auto-ranked 3D metal trophies on pedestals)
# ---------------------------------------------------------------------------
def render_trophies(gh: dict[str, Any], fonts: FontKit, static: bool) -> str:
    c = CardCanvas(1280, 326, fonts, static=static)
    draw_card_frame(c)

    c.add(c.text(36, 42, "TROPHY CABINET", font_key="bricolage-800", size=22, fill=TEXT_MAIN))
    c.add(c.text(36, 64, "7 auto-ranked 3D metal trophies · gold, silver & bronze tiers", font_key="mono-400", size=12, fill=TEXT_MUTED))

    specs = [
        ("Commits", gh["commits"], (300, 120, 30)),
        ("Stars", gh["stars"], (45, 20, 5)),
        ("PRs", gh["prs"], (25, 10, 2)),
        ("Repos", gh["repos"], (15, 8, 2)),
        ("Followers", gh["followers"], (25, 10, 2)),
        ("Issues", gh["issues"], (25, 18, 5)),
        ("Years", gh["years"], (3, 2, 1)),
    ]

    tiers = {
        "gold": ("#FFF3B8", "#FFD45C", "#B87A14", "S"),
        "silver": ("#FFFFFF", "#CFD6E0", "#76808F", "A"),
        "bronze": ("#FFD1B0", "#E09153", "#85471A", "B"),
    }

    c.add_def(
        '<linearGradient id="spotlight-cone" x1="0%" y1="0%" x2="0%" y2="100%">'
        '<stop offset="0%" stop-color="#FFD45C" stop-opacity="0.18"/>'
        '<stop offset="100%" stop-color="#FFD45C" stop-opacity="0"/>'
        "</linearGradient>"
    )

    # Cylindrical sliding metallic gradients per tier (turntable shine!)
    for tname, (hi, mid, lo, _) in tiers.items():
        if not static:
            c.add_def(
                f'<linearGradient id="metal-{tname}" x1="-100%" y1="0%" x2="100%" y2="0%">'
                f'<stop offset="0%" stop-color="{lo}"/>'
                f'<stop offset="25%" stop-color="{hi}"/>'
                f'<stop offset="50%" stop-color="{mid}"/>'
                f'<stop offset="75%" stop-color="{hi}"/>'
                f'<stop offset="100%" stop-color="{lo}"/>'
                f'<animate attributeName="x1" values="-100%;0%;-100%" dur="5s" repeatCount="indefinite"/>'
                f'<animate attributeName="x2" values="100%;200%;100%" dur="5s" repeatCount="indefinite"/>'
                f"</linearGradient>"
            )
        else:
            c.add_def(
                f'<linearGradient id="metal-{tname}" x1="0%" y1="0%" x2="100%" y2="0%">'
                f'<stop offset="0%" stop-color="{lo}"/>'
                f'<stop offset="35%" stop-color="{hi}"/>'
                f'<stop offset="70%" stop-color="{mid}"/>'
                f'<stop offset="100%" stop-color="{lo}"/>'
                f"</linearGradient>"
            )

    if not static:
        c.add_css(
            "@keyframes trophyFloat { 0%, 100% { transform: translateY(0px); } 50% { transform: translateY(-6px); } }"
        )

    for i, (label, val, (g_th, s_th, b_th)) in enumerate(specs):
        if val >= g_th:
            tname = "gold"
            next_th = g_th
        elif val >= s_th:
            tname = "silver"
            next_th = g_th
        else:
            tname = "bronze"
            next_th = s_th if val >= b_th else b_th

        _, mid_col, lo_col, rank_ch = tiers[tname]
        cx = 114.0 + i * 175.0
        # Spotlight cone
        c.add(f'<polygon points="{cx - 18:.1f},76 {cx + 18:.1f},76 {cx + 58:.1f},234 {cx - 58:.1f},234" fill="url(#spotlight-cone)"/>')

        # 3D Pedestal
        ped_y = 228.0
        c.add(f'<ellipse cx="{cx:.1f}" cy="{ped_y + 18:.1f}" rx="48" ry="12" fill="{BG_SURFACE}" stroke="{BORDER}"/>')
        c.add(f'<rect x="{cx - 48:.1f}" y="{ped_y:.1f}" width="96" height="18" fill="{BG_ELEVATED}"/>')
        c.add(f'<ellipse cx="{cx:.1f}" cy="{ped_y:.1f}" rx="48" ry="11" fill="#22252B" stroke="{mid_col}" stroke-opacity="0.4"/>')

        # Floating Trophy
        if not static:
            c.add_css(f".trp-f-{i} {{ animation: trophyFloat 3.6s ease-in-out {i * 0.25:.2f}s infinite; }}")
        c.add(f'<g class="trp-f-{i}">')
        # Handles
        c.add(f'<path d="M{cx - 22:.1f} 130c-13 0-16 18-4 25" fill="none" stroke="{mid_col}" stroke-width="4" stroke-linecap="round"/>')
        c.add(f'<path d="M{cx + 22:.1f} 130c13 0 16 18 4 25" fill="none" stroke="{mid_col}" stroke-width="4" stroke-linecap="round"/>')
        # Stem & Base
        c.add(f'<rect x="{cx - 6:.1f}" y="170" width="12" height="22" fill="url(#metal-{tname})"/>')
        c.add(f'<polygon points="{cx - 20:.1f},204 {cx + 20:.1f},204 {cx + 14:.1f},192 {cx - 14:.1f},192" fill="url(#metal-{tname})" stroke="{lo_col}" stroke-width="0.8"/>')
        # Cup body
        c.add(f'<path d="M{cx - 24:.1f} 122h48l-6 36c-2 10-9 16-18 16s-16-6-18-16z" fill="url(#metal-{tname})" stroke="{lo_col}" stroke-width="1"/>')
        c.add(f'<ellipse cx="{cx:.1f}" cy="122" rx="24" ry="6" fill="{mid_col}" stroke="{lo_col}" stroke-width="0.8"/>')
        # Engraved rank
        c.add(c.text(cx, 155, rank_ch, font_key="bricolage-800", size=22, fill="#1E170D", anchor="middle"))
        c.add("</g>")

        # Label, Value, Progress bar
        c.add(c.text(cx, 266, label.upper(), font_key="mono-400", size=11, fill=TEXT_MAIN, anchor="middle"))
        c.add(c.text(cx, 284, f"{val} · {tname}", font_key="mono-400", size=10.5, fill=mid_col, anchor="middle"))
        pw = 96.0
        prog = min(1.0, max(0.12, val / max(1, next_th)))
        c.add(f'<rect x="{cx - pw / 2:.1f}" y="294" width="{pw:.1f}" height="6" rx="3" fill="{BG_SURFACE}"/>')
        c.add(f'<rect x="{cx - pw / 2:.1f}" y="294" width="{pw * prog:.1f}" height="6" rx="3" fill="{mid_col}"/>')

    return c.render()


# ---------------------------------------------------------------------------
# CARD 9: GitHub Achievements (Hexagon badges + original drawn glyphs + x2/x3)
# ---------------------------------------------------------------------------
def hex_points(cx: float, cy: float, r: float) -> str:
    pts = []
    for k in range(6):
        a = math.radians(-90 + k * 60)
        pts.append(f"{cx + r * math.cos(a):.1f},{cy + r * math.sin(a):.1f}")
    return " ".join(pts)


def draw_achievement_glyph(slug: str, cx: float, cy: float, col: str) -> str:
    if slug == "pull-shark":
        return f'<g transform="translate({cx},{cy})"><path d="M-16 8c6-12 16-22 24-24-3 10-1 18 6 24-10-1-20 1-30 0z" fill="{col}"/><circle cx="2" cy="-4" r="2.2" fill="{BG_DARK}"/></g>'
    if slug == "quickdraw":
        return f'<g transform="translate({cx},{cy})"><polygon points="3,-18 -12,2 -1,2 -4,18 13,-3 2,-3" fill="{col}"/></g>'
    if slug == "yolo":
        return f'<g transform="translate({cx},{cy})"><path d="M0-18c6 6 9 14 7 24l-7-4-7 4c-2-10 1-18 7-24z" fill="{col}"/><circle cx="0" cy="-4" r="3" fill="{BG_DARK}"/></g>'
    if slug == "pair-extraordinaire":
        return f'<g transform="translate({cx},{cy})"><circle cx="-8" cy="-4" r="7" fill="{col}"/><circle cx="8" cy="4" r="7" fill="{BUTTER}"/><path d="M-2 0h4" stroke="{BG_DARK}" stroke-width="2"/></g>'
    if slug == "starstruck":
        return f'<g transform="translate({cx},{cy})"><polygon points="0,-18 5,-6 18,-6 8,2 12,15 0,7 -12,15 -8,2 -18,-6 -5,-6" fill="{col}"/></g>'
    return f'<g transform="translate({cx},{cy})"><circle cx="0" cy="0" r="13" fill="none" stroke="{col}" stroke-width="3"/><circle cx="0" cy="0" r="5" fill="{col}"/><path d="M0-18v5M0 13v5M-18 0h5M13 0h5" stroke="{col}" stroke-width="2.5" stroke-linecap="round"/></g>'


def render_achievements(gh: dict[str, Any], fonts: FontKit, static: bool) -> str:
    c = CardCanvas(1280, 294, fonts, static=static)
    draw_card_frame(c)

    c.add(c.text(36, 42, "GITHUB ACHIEVEMENTS", font_key="bricolage-800", size=22, fill=TEXT_MAIN))
    sub = "scraped from github.com?tab=achievements" + (" (sample preview)" if gh["achievements_sample"] else "")
    c.add(c.text(36, 64, sub, font_key="mono-400", size=12, fill=BUTTER if gh["achievements_sample"] else TEXT_MUTED))

    ach_colors = [TANGERINE, BUTTER, SAGE, BLUSH, BUTTER, TANGERINE]
    items = gh["achievements"][:6]
    if not static:
        c.add_css(
            "@keyframes hexSpinFlip { "
            "0%, 40% { transform: scaleX(1) rotate(0deg); opacity: 1; } "
            "48% { transform: scaleX(0.1) rotate(-8deg); opacity: 0.7; } "
            "56%, 100% { transform: scaleX(1) rotate(0deg); opacity: 1; } "
            "}"
        )

    for i, a in enumerate(items):
        cx = 130.0 + i * 204.0
        cy = 160.0
        col = ach_colors[i % len(ach_colors)]
        if not static:
            c.add_css(f".ach-hex-{i} {{ transform-origin: {cx}px {cy}px; animation: hexSpinFlip 9s ease-in-out {i * 0.45:.2f}s infinite; }}")

        c.add(f'<g class="ach-hex-{i} rm-show">')
        c.add(f'<polygon points="{hex_points(cx, cy, 56)}" fill="{BG_ELEVATED}" stroke="{col}" stroke-width="2.5"/>')
        c.add(f'<polygon points="{hex_points(cx, cy, 46)}" fill="{BG_SURFACE}" stroke="{col}" stroke-opacity="0.35" stroke-width="1"/>')
        c.add(draw_achievement_glyph(a["slug"], cx, cy, col))
        if a.get("tier"):
            tx, ty = cx + 30, cy + 32
            c.add(f'<rect x="{tx - 15}" y="{ty - 11}" width="30" height="22" rx="11" fill="{col}" stroke="{BG_DARK}" stroke-width="2"/>')
            c.add(c.text(tx, ty + 4, a["tier"], font_key="mono-400", size=11, fill=BG_DARK, anchor="middle"))
        c.add("</g>")
        c.add(c.text(cx, 244, a["title"], font_key="bricolage-700", size=14.5, fill=TEXT_MAIN, anchor="middle"))
        c.add(c.text(cx, 264, a["desc"], font_key="mono-400", size=10.5, fill=TEXT_MUTED, anchor="middle"))

    return c.render()


# ---------------------------------------------------------------------------
# CARDS 10a-10d: Competitive Programming (4 solid-colour 630px cards)
# ---------------------------------------------------------------------------
def render_cp_card(item: dict[str, Any], idx: int, icons: dict[str, Any], fonts: FontKit, static: bool) -> str:
    c = CardCanvas(630, 206, fonts, static=static)
    bg = ACCENTS[item["color"]]
    draw_card_frame(c, r=18, fill=bg, stroke=shade_hex(bg, 0.85))

    c.add_def('<clipPath id="cp-clip"><rect x="1" y="1" width="628" height="204" rx="17"/></clipPath>')
    c.add_def(
        '<linearGradient id="shine-grad" x1="0%" y1="0%" x2="100%" y2="0%">'
        '<stop offset="0%" stop-color="#FFFFFF" stop-opacity="0"/>'
        '<stop offset="50%" stop-color="#FFFFFF" stop-opacity="0.34"/>'
        '<stop offset="100%" stop-color="#FFFFFF" stop-opacity="0"/>'
        "</linearGradient>"
    )

    if not static:
        c.add_css(
            "@keyframes shinePass { 0%, 60% { transform: translateX(-260px) skewX(-22deg); } 88%, 100% { transform: translateX(760px) skewX(-22deg); } } "
            ".cp-shine { animation: shinePass 6s ease-in-out infinite; } "
            "@keyframes cpFloat { 0%, 100% { transform: translateY(0px); } 50% { transform: translateY(-4px); } } "
            f".cp-float {{ animation: cpFloat 3.4s ease-in-out {idx * 0.3:.1f}s infinite; }} "
            "@keyframes barGrow { from { transform: scaleX(0); } to { transform: scaleX(1); } } "
            ".cp-prog { transform-origin: 28px 168px; animation: barGrow 1.1s ease-out both; }"
        )

    c.add('<g clip-path="url(#cp-clip)">')
    # Big faded logo watermark
    c.add(icon_group(icons, item["icon"], 534, 112, 168, fill=BG_DARK, opacity=0.11))
    # Shine sweep
    if not static:
        c.add('<rect x="0" y="-20" width="140" height="250" fill="url(#shine-grad)" class="cp-shine rm-hide"/>')
    c.add("</g>")

    # Foreground badge + platform header
    c.add('<g class="cp-float">')
    c.add(f'<rect x="28" y="24" width="44" height="44" rx="12" fill="{BG_DARK}"/>')
    c.add(icon_group(icons, item["icon"], 50, 46, 24, fill=bg))
    c.add("</g>")
    c.add(c.text(84, 44, item["platform"], font_key="bricolage-800", size=22, fill=BG_DARK))
    c.add(c.text(84, 64, item["handle"], font_key="mono-400", size=12, fill="#26292E"))

    # Metric + big value
    c.add(c.text(28, 94, item["metric_label"], font_key="mono-400", size=11, fill="#26292E"))
    c.add(c.text(28, 148, item["metric_value"], font_key="bricolage-800", size=44, fill=BG_DARK))

    # Sub-stats & progress bar
    c.add(c.text(245, 132, item["sub_left"], font_key="bricolage-700", size=13.5, fill=BG_DARK))
    c.add(c.text(245, 150, item["sub_right"], font_key="mono-400", size=11.5, fill="#26292E"))

    bar_w = 574.0
    fill_w = bar_w * (item["progress"] / 100.0)
    c.add(f'<rect x="28" y="168" width="{bar_w:.1f}" height="10" rx="5" fill="#0F1012" fill-opacity="0.18"/>')
    c.add(f'<rect x="28" y="168" width="{fill_w:.1f}" height="10" rx="5" fill="{BG_DARK}" class="cp-prog rm-show"/>')
    c.add(c.text(602, 192, f"{item['progress']}% goal", font_key="mono-400", size=10.5, fill="#26292E", anchor="end"))

    return c.render()


# ---------------------------------------------------------------------------
# CARDS 11a-11d: Pinned-Repo Style Project Cards (4 solid-colour 630px cards)
# ---------------------------------------------------------------------------
def render_project_card(proj: dict[str, Any], icons: dict[str, Any], fonts: FontKit, static: bool) -> str:
    c = CardCanvas(630, 224, fonts, static=static)
    bg = ACCENTS[proj["color"]]
    draw_card_frame(c, r=18, fill=bg, stroke=shade_hex(bg, 0.85))

    c.add_def('<clipPath id="proj-clip"><rect x="1" y="1" width="628" height="222" rx="17"/></clipPath>')
    c.add_def(
        '<linearGradient id="proj-shine" x1="0%" y1="0%" x2="100%" y2="0%">'
        '<stop offset="0%" stop-color="#FFFFFF" stop-opacity="0"/>'
        '<stop offset="50%" stop-color="#FFFFFF" stop-opacity="0.28"/>'
        '<stop offset="100%" stop-color="#FFFFFF" stop-opacity="0"/>'
        "</linearGradient>"
    )
    if not static:
        c.add_css(
            "@keyframes pShine { 0%, 65% { transform: translateX(-250px) skewX(-20deg); } 92%, 100% { transform: translateX(760px) skewX(-20deg); } } "
            ".p-shine { animation: pShine 7s ease-in-out infinite; }"
        )
        c.add('<g clip-path="url(#proj-clip)"><rect x="0" y="-20" width="130" height="270" fill="url(#proj-shine)" class="p-shine rm-hide"/></g>')

    # Repo icon + repo name + Public chip
    c.add(
        f'<g transform="translate(28, 28)">'
        f'<path d="M2 2.5A2.5 2.5 0 0 1 4.5 0h8.75a.75.75 0 0 1 .75.75v12.5a.75.75 0 0 1-.75.75h-2.5a.75.75 0 1 1 0-1.5h1.75v-2h-8a1 1 0 0 0-.714 1.7.75.75 0 0 1-1.072 1.05A2.495 2.495 0 0 1 2 11.5v-9zm10.5-1V9h-8c-.356 0-.694.074-1 .208V2.5a1 1 0 0 1 1-1h8z" fill="{BG_DARK}" transform="scale(1.25)"/>'
        f"</g>"
    )
    title_txt = fonts.truncate("bricolage-800", proj["title"], 22, 430)
    c.add(c.text(56, 44, title_txt, font_key="bricolage-800", size=22, fill=BG_DARK))
    c.add(c.text(56, 63, proj["name"], font_key="mono-400", size=11.5, fill="#26292E"))

    # Public chip
    pub_w = fonts.measure("mono-400", proj["visibility"], 11) + 20
    c.add(f'<rect x="{602 - pub_w:.1f}" y="26" width="{pub_w:.1f}" height="24" rx="12" fill="#0F1012" fill-opacity="0.12" stroke="#0F1012" stroke-opacity="0.35"/>')
    c.add(c.text(602 - pub_w / 2.0, 42, proj["visibility"], font_key="mono-400", size=11, fill=BG_DARK, anchor="middle"))

    # Two-line wrapped description
    lines = fonts.wrap_lines("bricolage-500", proj["description"], 15.5, 574, max_lines=2)
    for li, line in enumerate(lines):
        c.add(c.text(28, 104 + li * 24, line, font_key="bricolage-500", size=15.5, fill=BG_DARK))

    # Bottom row: primary language pill + tech-logo chips
    lang_w = fonts.measure("mono-400", proj["language"], 12) + 34
    c.add(f'<rect x="28" y="168" width="{lang_w:.1f}" height="30" rx="15" fill="{BG_DARK}"/>')
    c.add(f'<circle cx="44" cy="183" r="4.5" fill="{bg}"/>')
    c.add(c.text(56, 187, proj["language"], font_key="mono-400", size=12, fill=TEXT_MAIN))

    # Tech-logo chips right-aligned
    chip_x = 602.0
    for slug in reversed(proj["tech"][:4]):
        chip_x -= 36.0
        c.add(f'<circle cx="{chip_x + 16:.1f}" cy="183" r="15" fill="{BG_DARK}"/>')
        c.add(icon_group(icons, slug, chip_x + 16, 183, 17, fill=bg))
        chip_x -= 6.0

    return c.render()


# ---------------------------------------------------------------------------
# CARD 12a-12g: 7 Link Buttons + Card 13: Monospace Footer
# ---------------------------------------------------------------------------
def render_link_button(link: dict[str, Any], idx: int, icons: dict[str, Any], fonts: FontKit, static: bool) -> str:
    c = CardCanvas(172, 58, fonts, static=static)
    draw_card_frame(c, r=14, fill=BG_DARK, stroke=BORDER)

    acc = link["accent"]
    if not static:
        c.add_css(
            f"@keyframes glowPulse{idx} {{ 0%, 100% {{ opacity: 0.45; transform: scaleX(0.65); }} 50% {{ opacity: 1; transform: scaleX(1); }} }} "
            f".btn-ul-{idx} {{ transform-origin: 86px 50px; animation: glowPulse{idx} 3.2s ease-in-out {idx * 0.25:.2f}s infinite; }}"
        )

    lbl_w = fonts.measure("bricolage-700", link["label"], 15)
    total_w = 20.0 + 8.0 + lbl_w
    start_x = (172.0 - total_w) / 2.0
    c.add(icon_group(icons, link["icon"], start_x + 10.0, 27, 20, fill=acc))
    c.add(c.text(start_x + 28.0, 32, link["label"], font_key="bricolage-700", size=15, fill=TEXT_MAIN))
    c.add(f'<rect x="22" y="49" width="128" height="3" rx="1.5" fill="{acc}" class="btn-ul-{idx} rm-show"/>')
    return c.render()


def render_footer(fonts: FontKit, static: bool) -> str:
    c = CardCanvas(1280, 102, fonts, static=static)
    draw_card_frame(c)

    msg = "Thanks for stopping by — let's build something that scales."
    msg_size = 18.0
    full_w = fonts.measure("mono-400", msg, msg_size)
    start_x = (1280.0 - full_w - 16.0) / 2.0
    y = 57.0

    if static:
        c.add(c.text(start_x, y, msg, font_key="mono-400", size=msg_size, fill=TEXT_MAIN))
        c.add(f'<rect x="{start_x + full_w + 5:.1f}" y="{y - 14:.1f}" width="10" height="18" rx="2" fill="{TANGERINE}"/>')
    else:
        n_chars = len(msg)
        c.add_def(
            f'<clipPath id="ftr-clip"><rect x="{start_x:.1f}" y="30" width="0" height="40" class="ftr-box"/></clipPath>'
        )
        c.add_css(
            f"@keyframes ftrType {{ 0% {{ width: 0px; }} 60%, 88% {{ width: {full_w + 2:.1f}px; }} 96%, 100% {{ width: 0px; }} }} "
            f"@keyframes ftrCur {{ 0% {{ transform: translateX(0px); }} 60%, 88% {{ transform: translateX({full_w + 5:.1f}px); }} 96%, 100% {{ transform: translateX(0px); }} }} "
            "@keyframes ftrBlink { 0%, 49% { opacity: 1; } 50%, 100% { opacity: 0.15; } } "
            f".ftr-box {{ animation: ftrType 10s steps({n_chars}) infinite; }} "
            f".ftr-cur-pos {{ animation: ftrCur 10s steps({n_chars}) infinite; }} "
            ".ftr-cur-blink { animation: ftrBlink 0.7s steps(1) infinite; }"
        )
        c.add('<g clip-path="url(#ftr-clip)">')
        c.add(c.text(start_x, y, msg, font_key="mono-400", size=msg_size, fill=TEXT_MAIN))
        c.add("</g>")
        c.add(f'<g class="ftr-cur-pos"><rect x="{start_x:.1f}" y="{y - 14:.1f}" width="10" height="18" rx="2" fill="{TANGERINE}" class="ftr-cur-blink"/></g>')

    return c.render()


def validate_svg_xml(svg_text: str, filename: str) -> None:
    try:
        ET.fromstring(svg_text)
    except ET.ParseError as exc:
        raise RuntimeError(f"XML validation failed for {filename}: {exc}") from exc


def main() -> int:
    static = os.environ.get("STATIC", "0") == "1" or "--static" in sys.argv
    token = os.environ.get("GITHUB_TOKEN", "").strip()

    cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    icons = json.loads(ICONS_PATH.read_text(encoding="utf-8"))
    fonts = FontKit(FONTS_DIR)

    username = cfg["username"]
    avatar_img, avatar_uri = fetch_avatar(username)
    gh = fetch_github_data(username, token)

    CARDS_DIR.mkdir(parents=True, exist_ok=True)
    outputs: dict[str, str] = {
        "01-header.svg": render_header(cfg, gh, icons, fonts, avatar_img, avatar_uri, static),
        "02-about-chat.svg": render_about_chat(cfg, fonts, avatar_uri, static),
        "03-tech-stack.svg": render_tech_stack(cfg, icons, fonts, static),
        "04a-stats.svg": render_stats_half(gh, fonts, static),
        "04b-languages.svg": render_languages_half(gh, fonts, static),
        "05-streak.svg": render_streak(gh, fonts, static),
        "06-tetris.svg": render_tetris(gh, fonts, static),
        "07-activity-ribbon.svg": render_activity_ribbon(gh, fonts, static),
        "08-trophies.svg": render_trophies(gh, fonts, static),
        "09-achievements.svg": render_achievements(gh, fonts, static),
        "13-footer.svg": render_footer(fonts, static),
    }

    for i, cp in enumerate(cfg["competitive_programming"][:4]):
        slug = cp["icon"]
        outputs[f"10{chr(97 + i)}-{slug}.svg"] = render_cp_card(cp, i, icons, fonts, static)

    for i, proj in enumerate(cfg["projects"][:4]):
        outputs[f"11{chr(97 + i)}-project-{i + 1}.svg"] = render_project_card(proj, icons, fonts, static)

    for i, lnk in enumerate(cfg["links"][:7]):
        slug = lnk["icon"]
        outputs[f"12{chr(97 + i)}-link-{slug}.svg"] = render_link_button(lnk, i, icons, fonts, static)

    for fname, content in sorted(outputs.items()):
        validate_svg_xml(content, fname)
        (CARDS_DIR / fname).write_text(content, encoding="utf-8")

    mode = "STATIC=1" if static else "animated"
    src = "sample fallback" if gh["is_sample"] else "live GraphQL"
    print(f"Rendered {len(outputs)} SVGs to {CARDS_DIR} ({mode}, data={src})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
