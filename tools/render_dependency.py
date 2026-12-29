#!/usr/bin/env python3
"""Render milestones/dependency.svg from the fixed M0..M5 dependency chain."""
import html
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
NODES = [
    ("M0", "Receipt & evidence freeze", "H0-H2"),
    ("M1", "Diagnose faults & quantify damage", "H2-H10"),
    ("M2", "Reference recovery implementation", "H10-H24"),
    ("M3", "Independent judge suite & baselines", "H24-H40"),
    ("M4", "Mutation testing of the judge", "H40-H56"),
    ("M5", "Model trial, audit, provenance, package", "H56-H72"),
]
EDGES = [("M0", "M1"), ("M1", "M2"), ("M1", "M3"), ("M2", "M3"), ("M2", "M4"),
         ("M3", "M4"), ("M4", "M5"), ("M3", "M5")]

def main() -> None:
    width, height = 1180, 260
    box_w, box_h = 170, 86
    pos = {}
    for i, (mid, title, window) in enumerate(NODES):
        col, row = i % 3, i // 3
        pos[mid] = (30 + col * 385, 30 + row * 130)
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
             '<defs><marker id="arrow" markerWidth="10" markerHeight="10" refX="9" refY="3" orient="auto">',
             '<path d="M0,0 L0,6 L9,3 z" fill="#334155"/></marker></defs>',
             '<rect width="100%" height="100%" fill="#f8fafc"/>',
             '<text x="30" y="242" font-family="Arial, sans-serif" font-size="14" fill="#64748b">Finmid task 17006 - milestone dependency graph (M0 to M5, H0-H72)</text>']
    for src, dst in EDGES:
        x1, y1 = pos[src]
        x2, y2 = pos[dst]
        if (y1 == y2):
            parts.append(f'<path d="M{x1+box_w},{y1+box_h//2} L{x2},{y2+box_h//2}" stroke="#334155" stroke-width="2" fill="none" marker-end="url(#arrow)"/>')
        else:
            parts.append(f'<path d="M{x1+box_w//2},{y1+box_h} L{x2+box_w//2},{y2}" stroke="#334155" stroke-width="2" fill="none" marker-end="url(#arrow)"/>')
    for mid, title, window in NODES:
        x, y = pos[mid]
        parts.append(f'<rect x="{x}" y="{y}" width="{box_w}" height="{box_h}" rx="10" fill="#ffffff" stroke="#1e293b" stroke-width="2"/>')
        parts.append(f'<text x="{x+12}" y="{y+24}" font-family="Arial, sans-serif" font-size="15" font-weight="bold" fill="#0f172a">{html.escape(mid)}</text>')
        parts.append(f'<text x="{x+12}" y="{y+42}" font-family="Arial, sans-serif" font-size="11" fill="#334155">{html.escape(window)}</text>')
        words, line, lines = title.split(" "), "", []
        for word in words:
            candidate = (line + " " + word).strip()
            if len(candidate) > 24:
                lines.append(line); line = word
            else:
                line = candidate
        lines.append(line)
        for j, text in enumerate(lines[:2]):
            parts.append(f'<text x="{x+12}" y="{y+60+j*14}" font-family="Arial, sans-serif" font-size="11" fill="#334155">{html.escape(text)}</text>')
    parts.append("</svg>")
    (ROOT / "milestones" / "dependency.svg").write_text("\n".join(parts), encoding="utf-8")
    print("dependency.svg written")


if __name__ == "__main__":
    main()
