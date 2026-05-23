"""Document Graph tab — the living entity graph.

Replaces the doc-level mermaid view. Entities (FR-007, STORY-2.1,
MARKET-FINDING-3, COMP-Auth, etc.) appear as cards arranged left-to-right
by their pipeline stage. Traces between them render as SVG arrows.

Clicking an entity highlights its full lineage (ancestors + descendants).
"""

from __future__ import annotations

import asyncio
import json
from typing import Optional

from nicegui import ui

def _html_escape(s: str) -> str:
    # Escape for use as the value of an HTML attribute.
    return (
        s.replace("&", "&amp;")
         .replace('"', "&quot;")
         .replace("<", "&lt;")
         .replace(">", "&gt;")
    )


from ..entity_extraction import (
    KIND_COMPETITOR,
    KIND_COMPONENT,
    KIND_DATA_FLOW,
    KIND_DECISION,
    KIND_EPIC,
    KIND_FEATURE,
    KIND_MARKET_FINDING,
    KIND_PERSONA,
    KIND_REQUIREMENT,
    KIND_RISK,
    KIND_SEGMENT,
    KIND_STORY,
    KIND_UX_FLOW,
    KIND_OPEN_QUESTION,
)


# Pipeline columns (left -> right). Each entity-kind drops into a column.
_COLUMNS = (
    ("research",     "🔎 Research",   (KIND_MARKET_FINDING, KIND_COMPETITOR, KIND_SEGMENT)),
    ("requirements", "📋 Requirements", (KIND_PERSONA, KIND_REQUIREMENT, KIND_FEATURE)),
    ("solution",     "🏗 Solution",   (KIND_COMPONENT, KIND_DATA_FLOW, KIND_DECISION, KIND_UX_FLOW)),
    ("plan",         "📦 Plan",       (KIND_EPIC, KIND_STORY)),
    ("risks",        "⚠ Risks",       (KIND_RISK, KIND_OPEN_QUESTION)),
)

# Entity kind -> {label, color (hex), badge}
_KIND_STYLE = {
    KIND_MARKET_FINDING: {"label": "Market finding", "color": "#3b82f6"},
    KIND_COMPETITOR:    {"label": "Competitor",     "color": "#6366f1"},
    KIND_SEGMENT:       {"label": "Segment",        "color": "#0ea5e9"},
    KIND_PERSONA:       {"label": "Persona",        "color": "#a855f7"},
    KIND_REQUIREMENT:   {"label": "Requirement",    "color": "#8b5cf6"},
    KIND_FEATURE:       {"label": "Feature",        "color": "#c026d3"},
    KIND_COMPONENT:     {"label": "Component",      "color": "#f59e0b"},
    KIND_DATA_FLOW:     {"label": "Data flow",      "color": "#d97706"},
    KIND_DECISION:      {"label": "Decision",       "color": "#eab308"},
    KIND_UX_FLOW:       {"label": "UX flow",        "color": "#fb7185"},
    KIND_EPIC:          {"label": "Epic",           "color": "#10b981"},
    KIND_STORY:         {"label": "Story",          "color": "#22c55e"},
    KIND_RISK:          {"label": "Risk",           "color": "#ef4444"},
    KIND_OPEN_QUESTION: {"label": "Open question",  "color": "#f87171"},
}


def render_graph(harness, project, studio) -> None:
    # Inject the interactive JS once per page render. It self-installs on
    # first call (guarded by window.__bmadGraphInstalled) and watches the
    # DOM for new entity cards via MutationObserver.
    ui.add_head_html(f"<script>{_GRAPH_JS_BODY}</script>")

    with ui.column().classes("w-full h-full p-0 m-0 bg-slate-950 gap-0").style(
        "height:100%;display:flex;flex-direction:column;"
    ):
        # Header
        with ui.row().classes(
            "no-wrap items-center w-full px-4 py-2 bg-slate-900/40 "
            "border-b border-slate-800"
        ).style("flex:0 0 auto;gap:12px;"):
            ui.label("Content graph").classes("text-sm font-semibold text-slate-300")
            ui.label(
                "Click a card to highlight its lineage. "
                "Cards are entities the agent extracted from your docs."
            ).classes("text-[10px] text-slate-500 italic")
            ui.label("").style("flex:1 1 0;")
            async def refresh():
                await _paint(studio, graph_root)
            ui.button("Refresh", icon="refresh", on_click=refresh).props(
                "dense flat color=slate-3"
            ).classes("text-xs")

        # Legend
        with ui.row().classes(
            "no-wrap items-center w-full px-4 py-1.5 bg-slate-900/30 "
            "border-b border-slate-800 overflow-x-auto"
        ).style("flex:0 0 auto;gap:12px;"):
            for k, style in _KIND_STYLE.items():
                with ui.row().classes("items-center gap-1").style("flex:0 0 auto;"):
                    ui.label("●").style(f"color:{style['color']};font-size:10px;")
                    ui.label(style["label"]).classes("text-[10px] text-slate-400")

        # Graph body — single container we re-render on refresh.
        graph_root = ui.column().classes("w-full bg-slate-950 overflow-auto").style(
            "flex:1 1 0;min-height:0;padding:16px;gap:0;"
        )

    asyncio.create_task(_paint(studio, graph_root))


async def _paint(studio, graph_root) -> None:
    data = await studio.get_content_graph()
    entities = [e for e in data["entities"] if e.status == "active"]
    traces = data["traces"]

    graph_root.clear()

    if not entities:
        with graph_root:
            ui.label("No entities extracted yet.").classes(
                "text-sm text-slate-500 italic"
            )
            ui.label(
                "As you draft documents (✨ in the Workspace tab), the agent "
                "will pull out structured entities (requirements, stories, "
                "components…) and traces between them. They'll appear here."
            ).classes("text-xs text-slate-600 mt-1")
        return

    # Bucket entities by column id
    columns_to_entities: dict[str, list] = {col_id: [] for col_id, _, _ in _COLUMNS}
    misc: list = []
    for e in entities:
        placed = False
        for col_id, _, kinds in _COLUMNS:
            if e.kind in kinds:
                columns_to_entities[col_id].append(e)
                placed = True
                break
        if not placed:
            misc.append(e)
    if misc:
        columns_to_entities.setdefault("other", []).extend(misc)

    # Build entities-by-id + traces JSON to embed for client-side highlight logic.
    entities_payload = [
        {
            "id": e.id,
            "stable_id": e.stable_id,
            "kind": e.kind,
            "label": e.label,
            "color": _KIND_STYLE.get(e.kind, {"color": "#94a3b8"})["color"],
        }
        for e in entities
    ]
    traces_payload = [
        {"source": t.source_entity_id, "target": t.target_entity_id, "kind": t.kind}
        for t in traces
    ]

    with graph_root:
        # The scrollable wrapper has position:relative so the SVG overlay can
        # absolute-position itself over the column row. We keep the columns
        # row inside this wrapper and let it overflow with normal horizontal
        # scroll inside graph_root — never escape out to the outer tabs.
        with ui.element("div").classes("relative").style(
            "position:relative;width:100%;overflow-x:auto;"
        ) as wrap:
            # Columns
            with ui.row().classes("no-wrap items-start gap-3").style(
                "padding:0;"
            ):
                for col_id, col_label, kinds in _COLUMNS:
                    col_entities = columns_to_entities.get(col_id, [])
                    with ui.column().classes(
                        "bg-slate-900/40 border border-slate-800 rounded p-2"
                    ).style(
                        "min-width:240px;max-width:260px;flex:0 0 auto;gap:6px;"
                    ):
                        ui.label(col_label).classes(
                            "text-[10px] font-bold tracking-wider text-slate-400 uppercase"
                        )
                        ui.label(f"{len(col_entities)} entity(s)").classes(
                            "text-[9px] text-slate-600"
                        )
                        ui.separator().classes("my-1")
                        if not col_entities:
                            ui.label("(none yet)").classes(
                                "text-[10px] text-slate-600 italic"
                            )
                        for e in col_entities:
                            _render_card(e)

                # 'other' column for anything that didn't match a known kind
                misc_entities = columns_to_entities.get("other", [])
                if misc_entities:
                    with ui.column().classes(
                        "bg-slate-900/40 border border-slate-800 rounded p-2"
                    ).style(
                        "min-width:240px;max-width:260px;flex:0 0 auto;gap:6px;"
                    ):
                        ui.label("OTHER").classes(
                            "text-[10px] font-bold tracking-wider text-slate-400 uppercase"
                        )
                        for e in misc_entities:
                            _render_card(e)

    # Drop the graph data as a hidden div with a data-attr. We use ui.html
    # because NiceGUI's ui.element('div').props(...) parses the props as
    # Quasar-style and corrupts the layout with our JSON data attribute.
    data_blob = json.dumps({
        "entities": entities_payload,
        "traces": traces_payload,
    })
    with graph_root:
        ui.html(
            f'<div id="bmad-graph-data" '
            f'data-graph="{_html_escape(data_blob)}" '
            f'style="display:none"></div>'
        )


def _render_card(e) -> None:
    style = _KIND_STYLE.get(e.kind, {"label": e.kind, "color": "#94a3b8"})
    color = style["color"]
    with ui.element("div").classes(
        "bmad-entity-card cursor-pointer hover:brightness-125"
    ).props(f"data-entity-id={e.id} data-stable-id={e.stable_id}").style(
        f"border-left:3px solid {color};"
        f"background:#0f172a;padding:6px 8px;border-radius:4px;"
        f"transition:opacity .15s;"
    ):
        ui.label(e.stable_id).classes("text-[10px] font-mono").style(
            f"color:{color};"
        )
        ui.label(e.label).classes("text-[11px] text-slate-200 leading-tight").style(
            "display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;"
            "overflow:hidden;"
        )


# Client-side: draw the SVG arrows after the page renders + handle clicks.
# Used by `ui.run_javascript`, so it's raw JS, not wrapped in a <script> tag.
_GRAPH_JS_BODY = r"""
function bmadGraphInstall(){
  if(window.__bmadGraphInstalled) return;
  // Defer until DOM is ready — we install in <head>, so document.body
  // may not exist yet, which makes bindClicks throw and silently abort.
  if(document.readyState === 'loading' || !document.body){
    document.addEventListener('DOMContentLoaded', bmadGraphInstall);
    setTimeout(bmadGraphInstall, 100);
    return;
  }
  window.__bmadGraphInstalled = true;

  function getData(){
    const el = document.getElementById('bmad-graph-data');
    if(!el) return null;
    const raw = el.getAttribute('data-graph') || el.dataset.graph || el.textContent;
    if(!raw) return null;
    try { return JSON.parse(raw); } catch(e){ return null; }
  }

  function findGraphRoot(){
    // The wrap div is the closest common ancestor of all entity cards.
    const cards = document.querySelectorAll('.bmad-entity-card');
    if(!cards.length) return null;
    // Walk up from the first card until we find an ancestor that contains all cards.
    let node = cards[0].parentElement;
    while(node && node !== document.body){
      let containsAll = true;
      for(const c of cards){
        if(!node.contains(c)){ containsAll = false; break; }
      }
      if(containsAll) return node;
      node = node.parentElement;
    }
    return null;
  }

  function ensureSvg(root){
    let svg = root.querySelector('svg.bmad-graph-arrows');
    if(svg) return svg;
    const svgNS = 'http://www.w3.org/2000/svg';
    svg = document.createElementNS(svgNS, 'svg');
    svg.setAttribute('class', 'bmad-graph-arrows');
    Object.assign(svg.style, {
      position: 'absolute', top: '0', left: '0',
      pointerEvents: 'none', zIndex: '1',
    });
    // Defs with arrow marker
    const defs = document.createElementNS(svgNS, 'defs');
    const marker = document.createElementNS(svgNS, 'marker');
    marker.setAttribute('id', 'bmad-arrow');
    marker.setAttribute('viewBox', '0 0 10 10');
    marker.setAttribute('refX', '8');
    marker.setAttribute('refY', '5');
    marker.setAttribute('markerWidth', '6');
    marker.setAttribute('markerHeight', '6');
    marker.setAttribute('orient', 'auto-start-reverse');
    const path = document.createElementNS(svgNS, 'path');
    path.setAttribute('d', 'M 0 0 L 10 5 L 0 10 z');
    path.setAttribute('fill', '#64748b');
    marker.appendChild(path);
    defs.appendChild(marker);
    svg.appendChild(defs);
    // Make sure parent is positioned
    if(getComputedStyle(root).position === 'static'){
      root.style.position = 'relative';
    }
    root.insertBefore(svg, root.firstChild);
    return svg;
  }

  function draw(){
    const data = getData();
    if(!data) return;
    const root = findGraphRoot();
    if(!root) return;
    const svg = ensureSvg(root);
    // Clear existing edges
    [...svg.querySelectorAll('path.bmad-edge')].forEach(p => p.remove());

    const rect = root.getBoundingClientRect();
    svg.setAttribute('width', rect.width);
    svg.setAttribute('height', rect.height);
    svg.setAttribute('viewBox', `0 0 ${rect.width} ${rect.height}`);

    // Build id -> rect
    const cardRects = {};
    document.querySelectorAll('.bmad-entity-card').forEach(c => {
      const id = c.getAttribute('data-entity-id');
      const r = c.getBoundingClientRect();
      cardRects[id] = {
        x: r.left - rect.left, y: r.top - rect.top,
        w: r.width, h: r.height,
      };
    });

    const svgNS = 'http://www.w3.org/2000/svg';
    for(const t of data.traces){
      const s = cardRects[t.source];
      const g = cardRects[t.target];
      if(!s || !g) continue;
      // Source: right edge midpoint; Target: left edge midpoint
      let sx = s.x + s.w, sy = s.y + s.h/2;
      let gx = g.x,       gy = g.y + g.h/2;
      // If target is to the LEFT of source, route the arrow backwards
      if(gx < sx){
        sx = s.x;       sy = s.y + s.h/2;
        gx = g.x + g.w; gy = g.y + g.h/2;
      }
      const dx = Math.max(40, Math.abs(gx - sx) * 0.4);
      const cx1 = sx + dx, cy1 = sy;
      const cx2 = gx - dx, cy2 = gy;
      const p = document.createElementNS(svgNS, 'path');
      p.setAttribute('class', 'bmad-edge');
      p.setAttribute(
        'd',
        `M ${sx} ${sy} C ${cx1} ${cy1}, ${cx2} ${cy2}, ${gx} ${gy}`
      );
      p.setAttribute('stroke', '#475569');
      p.setAttribute('stroke-width', '1.2');
      p.setAttribute('fill', 'none');
      p.setAttribute('opacity', '0.5');
      p.setAttribute('marker-end', 'url(#bmad-arrow)');
      p.dataset.source = t.source;
      p.dataset.target = t.target;
      p.dataset.kind = t.kind;
      svg.appendChild(p);
    }
  }

  function computeLineage(focusId){
    const data = getData();
    if(!data) return new Set();
    const incoming = {}, outgoing = {};
    for(const t of data.traces){
      (outgoing[t.source] = outgoing[t.source] || []).push(t.target);
      (incoming[t.target] = incoming[t.target] || []).push(t.source);
    }
    const seen = new Set([focusId]);
    // Walk ancestors
    let frontier = [focusId];
    while(frontier.length){
      const nf = [];
      for(const f of frontier){
        for(const a of (incoming[f] || [])){
          if(!seen.has(a)){ seen.add(a); nf.push(a); }
        }
      }
      frontier = nf;
    }
    // Walk descendants
    frontier = [focusId];
    while(frontier.length){
      const nf = [];
      for(const f of frontier){
        for(const d of (outgoing[f] || [])){
          if(!seen.has(d)){ seen.add(d); nf.push(d); }
        }
      }
      frontier = nf;
    }
    return seen;
  }

  function highlight(focusId){
    const lineage = computeLineage(focusId);
    document.querySelectorAll('.bmad-entity-card').forEach(c => {
      const id = c.getAttribute('data-entity-id');
      c.style.opacity = lineage.has(id) ? '1' : '0.18';
    });
    document.querySelectorAll('svg.bmad-graph-arrows path.bmad-edge').forEach(p => {
      const ok = lineage.has(p.dataset.source) && lineage.has(p.dataset.target);
      p.setAttribute('opacity', ok ? '0.95' : '0.05');
      p.setAttribute('stroke', ok ? '#60a5fa' : '#475569');
      p.setAttribute('stroke-width', ok ? '2' : '1');
    });
  }

  function clearHighlight(){
    document.querySelectorAll('.bmad-entity-card').forEach(c => { c.style.opacity = '1'; });
    document.querySelectorAll('svg.bmad-graph-arrows path.bmad-edge').forEach(p => {
      p.setAttribute('opacity', '0.5');
      p.setAttribute('stroke', '#475569');
      p.setAttribute('stroke-width', '1.2');
    });
  }

  function bindClicks(){
    document.body.addEventListener('click', (e) => {
      const card = e.target.closest('.bmad-entity-card');
      if(card){
        const id = card.getAttribute('data-entity-id');
        if(window.__bmadHighlight === id){
          clearHighlight(); window.__bmadHighlight = null;
        } else {
          highlight(id); window.__bmadHighlight = id;
        }
      } else if(e.target.closest('svg.bmad-graph-arrows')){
        // ignore
      } else {
        if(window.__bmadHighlight){
          clearHighlight(); window.__bmadHighlight = null;
        }
      }
    });
  }

  // Re-draw on a steady tick — cheap (idempotent draw, ~45 small SVG nodes)
  // and robust against NiceGUI's deferred tab-panel insertion. Hammering at
  // 1s feels live without measurably loading the page.
  bindClicks();
  setInterval(draw, 1000);
  window.addEventListener('resize', () => setTimeout(draw, 50));
  setTimeout(draw, 200);
}
bmadGraphInstall();
"""
