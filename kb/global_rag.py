"""Bonus — Microsoft GraphRAG-style Global Search using Louvain community summaries.

Builds communities over the semantic/mention projection of `out/graph.json` using
`networkx.community.louvain_communities`, summarizes each community once with the fast model,
and answers corpus-wide (`aggregation`) questions via Map-Reduce over the community summaries.

    python -m kb.global_rag --build
    python -m kb.global_rag "Which centrality measures documented by Nexus take link direction into account?"
"""
from __future__ import annotations

import argparse
import json
from collections import defaultdict

import networkx as nx

from . import config, llm
from .flat_rag import generate
from .graph_build import load

COMMUNITY_FILE = config.OUT / "community_summaries.json"
STRUCTURAL = {"IN_SECTION", "NEXT", "MEMBER_OF"}

COMMUNITY_SYSTEM = """You summarize one thematic community from the Graph Nexus JavaScript SDK knowledge graph.
Write a dense, factual summary (4-8 bullet points) covering the main APIs, features, options, defaults,
limitations, and relationships in the provided triples and pages.
Preserve exact API names, defaults, and page citations in square brackets like [slug]."""

MAP_SYSTEM = """You are the Map stage of GraphRAG Global Search.
Given one community summary and a user question, extract ONLY facts relevant to answering the question,
keeping all [slug] citations.
Reply with one JSON object: {"score": <int 0-100 relevance>, "points": "<relevant facts with [slug], or empty>"}."""


def _undirected_projection(g: nx.MultiDiGraph) -> nx.Graph:
    ug = nx.Graph()
    for n, d in g.nodes(data=True):
        if d.get("type") not in ("Section", "Object"):
            ug.add_node(n, **d)
    for u, v, d in g.edges(data=True):
        if u not in ug or v not in ug or u == v:
            continue
        rel = d.get("relation", "")
        if rel in STRUCTURAL:
            continue
        w = 3.0 if d.get("layer") == "llm" else (1.5 if rel in ("MENTIONS", "MENTIONED_IN") else 1.0)
        if ug.has_edge(u, v):
            ug[u][v]["weight"] += w
        else:
            ug.add_edge(u, v, weight=w)
    return ug


def _summarize_community(args: tuple[int, set[str], nx.MultiDiGraph]) -> dict:
    cid, nodes, g = args
    pages = sorted({n.split(":", 1)[1] for n in nodes if n.startswith("page:")})
    page_titles = [f"- [{n.split(':', 1)[1]}] {g.nodes[n].get('title', n)}"
                   for n in sorted(nodes) if n.startswith("page:")]
    llm_facts = []
    other_facts = []
    for u, v, d in g.edges(data=True):
        if u in nodes and v in nodes:
            src = d.get("source", "")
            u_lbl = g.nodes[u].get("label", u)
            v_lbl = g.nodes[v].get("label", v)
            if d.get("layer") == "llm":
                llm_facts.append(f"- {u_lbl} -[{d['relation']}]-> {v_lbl} [{src}] \"{d.get('evidence', '')}\"")
            elif d.get("relation") in ("MENTIONS", "MENTIONED_IN"):
                other_facts.append(f"- {u_lbl} -[{d['relation']}]-> {v_lbl} [{src}]")
    prompt = (
        f"Community #{cid} ({len(nodes)} nodes, {len(pages)} pages)\n\n"
        f"Pages:\n" + ("\n".join(page_titles[:25]) or "(none)") + "\n\n"
        f"Semantic triples:\n" + ("\n".join(llm_facts[:40]) or "(none)") + "\n\n"
        f"Key mentions:\n" + ("\n".join(other_facts[:25]) or "(none)")
    )
    summary = llm.chat(prompt, system=COMMUNITY_SYSTEM, tier="fast", max_tokens=600).strip()
    return {"id": cid, "size": len(nodes), "pages": pages, "summary": summary}


def build_communities(resolution: float = 1.0, min_nodes: int = 3) -> list[dict]:
    g = load()
    ug = _undirected_projection(g)
    raw_comms = nx.community.louvain_communities(ug, weight="weight", resolution=resolution, seed=42)
    # Keep non-trivial communities; merge tiny singletons/pairs only if needed, otherwise keep >= min_nodes
    comms = sorted([c for c in raw_comms if len(c) >= min_nodes], key=len, reverse=True)
    jobs = [(i, c, g) for i, c in enumerate(comms)]
    print(f"  summarizing {len(jobs)} Louvain communities ...")
    summaries = llm.pmap(_summarize_community, jobs)
    COMMUNITY_FILE.write_text(json.dumps(summaries, indent=2, ensure_ascii=False), encoding="utf-8")
    return summaries


def load_communities() -> list[dict]:
    if not COMMUNITY_FILE.exists():
        return build_communities()
    return json.loads(COMMUNITY_FILE.read_text(encoding="utf-8"))


def _map_community(args: tuple[str, dict]) -> dict:
    question, comm = args
    prompt = f"Question: {question}\n\nCommunity #{comm['id']} (pages: {', '.join(comm['pages'][:12])}):\n{comm['summary']}"
    raw = llm.chat(prompt, system=MAP_SYSTEM, tier="fast", max_tokens=400)
    parsed = llm.parse_json(raw, default={})
    if not isinstance(parsed, dict):
        parsed = {}
    try:
        score = int(parsed.get("score") or 0)
    except (TypeError, ValueError):
        score = 0
    points = str(parsed.get("points") or "").strip()
    return {"id": comm["id"], "score": score, "points": points, "pages": comm["pages"]}


def answer(question: str, top_k: int = 6) -> dict:
    comms = load_communities()
    mapped = llm.pmap(_map_community, [(question, c) for c in comms])
    kept = sorted([m for m in mapped if m["score"] > 0 and m["points"]],
                  key=lambda m: m["score"], reverse=True)[:top_k]
    if not kept:
        kept = sorted(mapped, key=lambda m: m["score"], reverse=True)[:3]
    context = "\n\n".join(
        f"[Community #{m['id']} | relevance={m['score']}]\n{m['points']}"
        for m in kept if m["points"]
    )
    ans = generate(question, context)
    known = {p for c in comms for p in c["pages"]}
    import re
    cited = [s for s in re.findall(r"\[([a-z0-9][a-z0-9-]*)", context + "\n" + ans) if s in known]
    return {
        "answer": ans,
        "pages": list(dict.fromkeys(cited)),
        "communities": len(comms),
        "used_communities": len(kept),
        "context_tokens": llm.approx_tokens(context),
    }


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--build", action="store_true")
    ap.add_argument("question", nargs="*")
    args = ap.parse_args()
    if args.build:
        llm.reset_usage()
        comms = build_communities()
        u = llm.reset_usage()
        print(json.dumps({"communities": len(comms), "calls": u.calls,
                          "input_tokens": u.input_tokens, "output_tokens": u.output_tokens,
                          "cost_usd": round(u.cost_usd(), 4)}, indent=2))
    else:
        q = " ".join(args.question) or "Which centrality measures documented by Nexus take link direction into account?"
        out = answer(q)
        print(out["answer"], "\n\npages:", ", ".join(out["pages"]))
