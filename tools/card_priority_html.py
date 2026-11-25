"""生成一个浏览用的 HTML：按流派列出「三选一」能拿到的候选卡（带卡面、名字、cost、效果）。

用浏览器打开生成的文件即可（图片用相对路径指向 config/card_art/skill_cards）。
"""

from __future__ import annotations

import argparse
import html
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "agent"))

from card_priority import PLANS, art_names, candidates, load_cards  # noqa: E402
from produce.catalog import normalize_name  # noqa: E402

ART = ROOT / "config" / "card_art" / "skill_cards"


def resolve_art(asset: str) -> Path | None:
    """卡面文件可能带偶像后缀（img_..._men-3_034-hmsz.png），先找同名，再找变体。"""
    direct = ART / f"{asset}.png"
    if direct.exists():
        return direct
    variants = sorted(ART.glob(f"{asset}-*.png"))
    return variants[0] if variants else None


def assets_by_name() -> dict[str, list[str]]:
    data = json.loads((ROOT / "config" / "card_art" / "index.json").read_text(encoding="utf-8"))
    mapping: dict[str, list[str]] = {}
    for asset, name in data["names"].items():
        mapping.setdefault(normalize_name(name), []).append(asset)
    return mapping


def build(out: Path) -> None:
    assets = assets_by_name()
    full = {card["name"]: card for card in load_cards()}
    sections = []
    for key, label in PLANS.items():
        plan, effect = key.split("/")
        rows = candidates(plan, effect, source={"produce"})
        cards = []
        for row in rows:
            paths = [resolve_art(asset) for asset in assets.get(normalize_name(row["name"]), [])]
            found = next((path for path in paths if path), None)
            image = found.relative_to(ROOT).as_posix() if found else ""
            cards.append(
                {
                    "name": row["name"],
                    "rarity": row["rarity"],
                    "cost": row["cost"],
                    "actions": row["actions"],
                    "description": row["description"],
                    "image": image,
                    "pIdol": (full.get(row["name"]) or {}).get("pIdolId") or "",
                }
            )
        sections.append({"key": key, "label": label, "cards": cards})

    body = []
    tabs = []
    for index, section in enumerate(sections):
        active = " active" if index == 0 else ""
        tabs.append(
            f'<button class="tab{active}" data-target="s{index}">{html.escape(section["label"])}'
            f'<span class="count">{len(section["cards"])}</span></button>'
        )
        names = "\n".join(card["name"] for card in section["cards"])
        cards_html = []
        for card in section["cards"]:
            img = (
                f'<img src="{html.escape(card["image"])}" loading="lazy" alt="">'
                if card["image"]
                else '<div class="noimg">无图</div>'
            )
            cards_html.append(
                f'<div class="card" data-name="{html.escape(card["name"])}">'
                f'<div class="art">{img}</div>'
                f'<div class="meta"><span class="rarity r{card["rarity"]}">{card["rarity"]}</span>'
                f'<span class="cost">{html.escape(card["cost"])}</span></div>'
                f'<div class="name">{html.escape(card["name"])}</div>'
                f'<div class="desc" title="{html.escape(card["actions"])}">{html.escape(card["description"] or card["actions"])}</div>'
                f"</div>"
            )
        body.append(
            f'<section id="s{index}" class="panel{active}">'
            f'<p class="hint">共 {len(section["cards"])} 张（仅「三选一」能拿到的 produce 卡，基础版）。'
            f'点卡名可复制。</p>'
            f'<div class="grid">{"".join(cards_html)}</div>'
            f'<textarea class="copylist" spellcheck="false">{html.escape(names)}</textarea>'
            f"</section>"
        )

    out.write_text(
        TEMPLATE.replace("{{TABS}}", "".join(tabs)).replace("{{BODY}}", "".join(body)),
        encoding="utf-8",
    )
    total = sum(len(section["cards"]) for section in sections)
    print(f"写出 {out}（{len(sections)} 个流派，共 {total} 张卡）")


TEMPLATE = """<!doctype html>
<html lang="ja"><head><meta charset="utf-8">
<title>HIF 卡牌优先表候选</title>
<style>
:root { color-scheme: light dark; }
body { font-family: "Yu Gothic UI", system-ui, sans-serif; margin: 0; background: #14161a; color: #e8e8ea; }
header { position: sticky; top: 0; background: #1b1e24; padding: 12px 16px; border-bottom: 1px solid #2b3038; z-index: 5; }
h1 { font-size: 15px; margin: 0 0 10px; font-weight: 600; color: #9fb2c8; }
.tabs { display: flex; gap: 8px; flex-wrap: wrap; }
.tab { background: #242932; color: #cfd6e0; border: 1px solid #333a45; border-radius: 8px; padding: 7px 12px; cursor: pointer; font-size: 13px; }
.tab.active { background: #2f6f4f; border-color: #3f8f66; color: #fff; }
.count { margin-left: 6px; opacity: .7; font-size: 11px; }
main { padding: 16px; }
.panel { display: none; }
.panel.active { display: block; }
.hint { color: #8b94a3; font-size: 12px; margin: 0 0 12px; }
.grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(150px, 1fr)); gap: 12px; }
.card { background: #1b1e24; border: 1px solid #2b3038; border-radius: 10px; padding: 8px; display: flex; flex-direction: column; gap: 6px; }
.art img { width: 100%; border-radius: 6px; display: block; background: #0e1014; }
.noimg { aspect-ratio: 1/1; display: grid; place-items: center; background: #23262c; border-radius: 6px; color: #6b7280; font-size: 12px; }
.meta { display: flex; justify-content: space-between; font-size: 11px; }
.rarity { padding: 1px 6px; border-radius: 4px; background: #2a2f38; color: #cbd5e1; }
.rSSR { background: #4a3a1f; color: #ffd479; }
.rSR { background: #2f2a45; color: #c4b5fd; }
.name { font-size: 13px; font-weight: 600; line-height: 1.3; cursor: pointer; }
.name:hover { color: #7ee2a8; }
.desc { font-size: 11px; color: #b3bcc9; line-height: 1.45; white-space: pre-line; }
.copylist { width: 100%; box-sizing: border-box; margin-top: 16px; min-height: 120px; background: #101317; color: #b9c3d1;
  border: 1px solid #2b3038; border-radius: 8px; padding: 10px; font-size: 12px; font-family: ui-monospace, monospace; }
</style></head><body>
<header><h1>HIF 卡牌优先表候选（produce·基础卡，可识别）</h1><div class="tabs">{{TABS}}</div></header>
<main>{{BODY}}</main>
<script>
document.querySelectorAll('.tab').forEach(function (tab) {
  tab.addEventListener('click', function () {
    document.querySelectorAll('.tab').forEach(function (t) { t.classList.remove('active'); });
    document.querySelectorAll('.panel').forEach(function (p) { p.classList.remove('active'); });
    tab.classList.add('active');
    document.getElementById(tab.dataset.target).classList.add('active');
  });
});
document.querySelectorAll('.name').forEach(function (el) {
  el.addEventListener('click', function () {
    navigator.clipboard.writeText(el.textContent.trim());
    var old = el.textContent; el.textContent = '已复制';
    setTimeout(function () { el.textContent = old; }, 700);
  });
});
</script></body></html>
"""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default=str(ROOT / "card_priority.html"))
    args = parser.parse_args(argv)
    build(Path(args.out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
