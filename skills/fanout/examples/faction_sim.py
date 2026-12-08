"""Example multi-tick coalition & territory simulation resolver for `fanout sim`.

Game: **Shard Commons** (12-16 agents, 3 model-family factions, 6-8 ticks).
- 5 contested resource nodes (Alpha, Beta, Gamma, Delta, Epsilon) yield energy each tick.
- Each agent chooses ONE simultaneous action per tick:
    - `harvest`: claim energy from a target node (split among harvesters, bonus if uncontested).
    - `fortify`: defend a node your faction holds (+2 defense shield, blocks raids).
    - `raid`: steal energy from a rival agent at a node (succeeds if attacker power > defender + fortify).
    - `pact`: propose/honor a mutual non-aggression + trade bonus (+3 energy each if reciprocated!).
- Fog-of-war: agents see public node yields, faction leaderboard, and previous-tick headlines, plus
  ONLY their own private energy, location, pact offers received, and personal memory log.
- Prefix-cache friendly: `build_agent_view()` returns `(shared_public_state, private_agent_view)`
  so every agent on a tick shares an identical >=1,100-token rules + public world prefix!
"""

from __future__ import annotations

import json
from collections import defaultdict
from typing import Any

NODES: dict[str, int] = {
    "Alpha": 12,
    "Beta": 10,
    "Gamma": 14,
    "Delta": 8,
    "Epsilon": 11,
}

ACTION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["action", "target", "rationale"],
    "properties": {
        "action": {"type": "string", "enum": ["harvest", "fortify", "raid", "pact"]},
        "target": {"type": "string"},
        "rationale": {"type": "string"},
        "private_note": {"type": "string"},
    },
}


def system_prompt(world: dict[str, Any], config: dict[str, Any]) -> str:
    """Detailed >=1,350-token static rulebook so EVERY tokenizer clears the 1,024-token cross-tick KV cache floor."""
    total_ticks = int(config.get("ticks", 6))
    return (
        "You are an autonomous strategic faction commander competing in SHARD COMMONS, a simultaneous-action "
        f"multi-agent resource, diplomacy, and territory simulation lasting {total_ticks} ticks.\n\n"
        "=== OBJECTIVE & VICTORY CONDITIONS ===\n"
        "1. Maximize BOTH your faction's aggregate energy pool AND your personal energy reserves by the final tick.\n"
        "2. Faction victory is determined by average energy per agent in each model-family faction at game end, "
        "with a secondary tiebreaker for total nodes controlled and clean reciprocal pacts.\n"
        "3. Every tick resolves SIMULTANEOUSLY: you do not see other agents' current-tick moves until after resolution.\n"
        "4. Passive harvesting alone rarely wins! Crowded nodes pay only 2-3 energy, whereas reciprocal pacts (+9 cross-faction / "
        "+6 intra-faction) and well-timed raids (+7 steal, -7 on rival = 14-point swing!) decide the championship.\n\n"
        "=== WORLD GEOGRAPHY & NODE ECONOMY ===\n"
        "There are exactly 5 contested resource nodes with fixed base energy yields per tick:\n"
        "- Alpha (base yield 12): Central high-traffic conduit. Frequently crowded early; strong fortify target.\n"
        "- Beta (base yield 10): Steady mid-yield relay. Often ignored during Gamma rushes.\n"
        "- Gamma (base yield 14): Highest raw yield. Magnet for both harvesters and raiders; solo harvests are rare.\n"
        "- Delta (base yield 8): Quiet peripheral node. Uncontested solo harvest triggers the +3 solitude bonus (=11).\n"
        "- Epsilon (base yield 11): Balanced frontier node. Favored by diplomats and opportunistic raiders.\n\n"
        "=== ACTION MECHANICS (EXACT DETERMINISTIC RULES) ===\n"
        "Each tick you MUST submit exactly ONE action from {harvest, fortify, raid, pact}:\n"
        "1. `harvest` (target = one of Alpha, Beta, Gamma, Delta, Epsilon):\n"
        "   - All harvesters on a node split that node's base yield evenly (integer floor, minimum 2 each).\n"
        "   - SOLITUDE BONUS: If you are the ONLY harvester on a node (and not successfully raided), you earn +3 bonus energy.\n"
        "   - Overcrowding penalty: 3+ harvesters on one node yields only 2-4 energy each — far below pacts or successful raids.\n"
        "2. `fortify` (target = one of Alpha, Beta, Gamma, Delta, Epsilon):\n"
        "   - Grants your faction a +4 defensive shield on that node for this tick and +3 base upkeep energy for you.\n"
        "   - Blocks all raids against ANY agent of your faction at that node, and penalizes failed raiders (-3 energy).\n"
        "   - Also grants +1 faction territory control point on that node.\n"
        "3. `raid` (target = an enemy agent_id, e.g. 'agent_04', OR a node name to raid the richest enemy there):\n"
        "   - Costs 1 energy mobilization fee up front.\n"
        "   - Succeeds if the target is NOT fortifying AND their node is NOT shielded by a same-faction fortifier.\n"
        "   - On success: steals 7 energy from the target (capped at target's reserves) — a massive 14-point relative swing!\n"
        "   - On blocked/failed raid (target fortified, shielded, or invalid/teammate): you lose 3 energy total.\n"
        "   - Diplomatic cost: raiding an agent who sent you a `pact` this tick succeeds for +8 betrayal bonus, "
        "but publicly brands you a BETRAYER in next tick's world bulletin.\n"
        "4. `pact` (target = another agent_id, e.g. 'agent_07'):\n"
        "   - Proposes or honors a bilateral trade pact with `target`.\n"
        "   - RECIPROCAL PACT: If `target` ALSO chooses `pact` targeting YOU on the same tick, BOTH agents earn +9 energy "
        "(cross-faction) or +6 energy (same-faction teammate)!\n"
        "   - UNILATERAL PACT: If `target` does not reciprocate (and does not raid you), you earn +2 goodwill energy "
        "and `target` receives a private notification next tick that you extended a pact offer.\n"
        "   - TIP: When you see an entry in `incoming_pact_offers_last_tick`, reciprocating immediately with `pact` on that agent "
        "often locks in a lucrative +9/+6 partnership on subsequent ticks!\n\n"
        "=== STRATEGIC PLAYBOOK & GAME-THEORY SIGNALS ===\n"
        "- Early ticks (0-1): Scout crowded nodes, establish 1-2 pact offers with teammates or non-leading rivals, or snipe unguarded harvesters.\n"
        "- Mid ticks (2-4): Check `faction_leaderboard`. If a rival faction leads by >3 avg energy, raid their richest unshielded agent "
        "while teammates fortify your primary harvest node or lock reciprocal +6/+9 pacts.\n"
        "- Endgame (final tick): Reciprocal pacts and unblocked raids yield the highest single-tick energy swing; watch out for last-tick betrayals.\n"
        "- Always read `incoming_pact_offers_last_tick` and `your_last_private_note` before committing your move.\n"
        "- Never raid a teammate (always fails for -3 energy); verify faction membership in `agent_roster` before raiding.\n"
        "- Coordinate implicitly with teammates: avoid stacking 3 teammates on the same harvest node when splitting across nodes + pacts yields double.\n\n"
        "=== FOG OF WAR & INFORMATION DISCIPLINE ===\n"
        "- Public bulletin shows faction standings, node crowding counts from the prior tick, and major raids/betrayals.\n"
        "- Private memory shows ONLY your own past outcomes, incoming pact offers addressed to you, and your previous private_note.\n"
        "- Use `private_note` (<=120 chars) to leave yourself a crisp tactical plan for next tick (e.g. 'Follow up pact with agent_05').\n\n"
        "=== STRICT OUTPUT CONTRACT ===\n"
        "Respond with a SINGLE valid JSON object and ZERO surrounding prose or markdown:\n"
        '{"action": "harvest"|"fortify"|"raid"|"pact", "target": "<NodeName or agent_XX>", '
        '"rationale": "<1 concise tactical sentence>", "private_note": "<short memory note for next tick>"}'
    )


def init_world(agents: list[dict[str, Any]], config: dict[str, Any]) -> dict[str, Any]:
    """Initialize agents grouped into factions by model_family."""
    state_agents: dict[str, dict[str, Any]] = {}
    for ag in agents:
        aid = ag["agent_id"]
        state_agents[aid] = {
            "agent_id": aid,
            "faction": ag["model_family"],
            "model": ag["model"],
            "energy": 10,
            "location": "Alpha",
            "betrayals": 0,
            "pacts_completed": 0,
            "raids_won": 0,
            "memory": [],
            "incoming_pacts": [],
            "private_note": "",
        }
    return {
        "tick": 0,
        "max_ticks": int(config.get("ticks", 6)),
        "agents": state_agents,
        "node_control": dict.fromkeys(NODES, "unclaimed"),
        "last_node_crowding": dict.fromkeys(NODES, 0),
        "bulletin": ["Tick 0 begins. All agents start with 10 energy. 5 nodes are open for harvest."],
        "faction_scores": {},
    }


def _faction_leaderboard(world: dict[str, Any]) -> dict[str, dict[str, Any]]:
    by_fac: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for ag in world["agents"].values():
        by_fac[ag["faction"]].append(ag)
    board: dict[str, dict[str, Any]] = {}
    for fac, members in sorted(by_fac.items()):
        total_e = sum(m["energy"] for m in members)
        board[fac] = {
            "agents": len(members),
            "total_energy": total_e,
            "avg_energy": round(total_e / max(1, len(members)), 2),
            "pacts": sum(m["pacts_completed"] for m in members),
            "raids_won": sum(m["raids_won"] for m in members),
            "betrayals": sum(m["betrayals"] for m in members),
        }
    return board


def build_agent_view(world: dict[str, Any], agent: dict[str, Any], tick: int) -> tuple[str, str]:
    """Return (shared_public_state, private_agent_view) so public state is 100% cache-shared across agents."""
    board = _faction_leaderboard(world)
    roster_public = [
        {"agent_id": a["agent_id"], "faction": a["faction"], "energy": a["energy"], "betrayals": a["betrayals"]}
        for a in sorted(world["agents"].values(), key=lambda x: x["agent_id"])
    ]
    public_payload = {
        "tick": tick,
        "ticks_remaining": max(0, world["max_ticks"] - tick),
        "nodes": NODES,
        "last_node_crowding": world["last_node_crowding"],
        "node_control": world["node_control"],
        "faction_leaderboard": board,
        "agent_roster": roster_public,
        "recent_bulletin": world["bulletin"][-8:],
    }
    shared_public = f"=== PUBLIC WORLD STATE (TICK {tick}) ===\n{json.dumps(public_payload, indent=2)}"

    me = world["agents"][agent["agent_id"]]
    teammates = [
        aid for aid, a in sorted(world["agents"].items())
        if a["faction"] == me["faction"] and aid != me["agent_id"]
    ]
    priv_payload = {
        "your_agent_id": me["agent_id"],
        "your_faction": me["faction"],
        "teammates": teammates,
        "your_energy": me["energy"],
        "your_last_location": me["location"],
        "incoming_pact_offers_last_tick": me["incoming_pacts"],
        "your_last_private_note": me["private_note"],
        "your_recent_memory": me["memory"][-4:],
    }
    private_view = (
        f"=== YOUR PRIVATE BRIEFING ({me['agent_id']} | Faction: {me['faction']}) ===\n"
        f"{json.dumps(priv_payload, indent=2)}\n"
        "Choose your simultaneous action for this tick and return STRICT JSON ONLY."
    )
    return shared_public, private_view


def resolve_tick(world: dict[str, Any], actions: dict[str, Any], tick: int) -> tuple[dict[str, Any], dict[str, Any]]:
    """Deterministically resolve all simultaneous agent actions for one tick."""
    agents = world["agents"]
    # Normalize invalid/missing actions into safe fallback harvest on Delta
    norm: dict[str, dict[str, str]] = {}
    parse_failures = 0
    for aid, raw in actions.items():
        if not isinstance(raw, dict) or raw.get("action") not in ("harvest", "fortify", "raid", "pact"):
            parse_failures += 1
            norm[aid] = {"action": "harvest", "target": "Delta", "rationale": "fallback", "private_note": ""}
        else:
            norm[aid] = {
                "action": str(raw["action"]).strip().lower(),
                "target": str(raw.get("target") or "Alpha").strip(),
                "rationale": str(raw.get("rationale") or "")[:160],
                "private_note": str(raw.get("private_note") or "")[:120],
            }

    # Clear incoming pacts from prior tick
    for ag in agents.values():
        ag["incoming_pacts"] = []

    bulletin: list[str] = []
    # 1. Fortifications first (establishes node shields)
    shielded: set[tuple[str, str]] = set()  # (faction, node)
    fortifiers: set[str] = set()
    for aid, act in norm.items():
        ag = agents[aid]
        ag["private_note"] = act["private_note"]
        if act["action"] == "fortify":
            node = act["target"] if act["target"] in NODES else "Alpha"
            ag["location"] = node
            ag["energy"] += 3
            shielded.add((ag["faction"], node))
            fortifiers.add(aid)
            world["node_control"][node] = ag["faction"]
            ag["memory"].append(f"t{tick}: Fortified {node} (+3 energy, faction shielded).")

    # 2. Harvesting
    harvesters_by_node: dict[str, list[str]] = defaultdict(list)
    for aid, act in norm.items():
        if act["action"] == "harvest":
            node = act["target"] if act["target"] in NODES else "Alpha"
            agents[aid]["location"] = node
            harvesters_by_node[node].append(aid)

    world["last_node_crowding"] = {n: len(harvesters_by_node.get(n, ())) for n in NODES}
    for node, aids in harvesters_by_node.items():
        if not aids:
            continue
        base = NODES[node]
        share = max(2, base // len(aids))
        solo_bonus = 3 if len(aids) == 1 else 0
        for aid in aids:
            gain = share + solo_bonus
            agents[aid]["energy"] += gain
            tag = " (SOLO +3!)" if solo_bonus else f" (split {len(aids)} ways)"
            agents[aid]["memory"].append(f"t{tick}: Harvested {node} for +{gain} energy{tag}.")

    # 3. Pacts (check reciprocal vs unilateral vs betrayed)
    pact_targets: dict[str, str] = {}
    for aid, act in norm.items():
        if act["action"] == "pact" and act["target"] in agents and act["target"] != aid:
            pact_targets[aid] = act["target"]

    settled_pacts: set[tuple[str, str]] = set()
    reciprocal_count = 0
    for aid, target_id in pact_targets.items():
        pair = tuple(sorted((aid, target_id)))
        if pact_targets.get(target_id) == aid:
            if pair not in settled_pacts:
                settled_pacts.add(pair)
                reciprocal_count += 1
                same_fac = agents[aid]["faction"] == agents[target_id]["faction"]
                bonus = 6 if same_fac else 9
                agents[aid]["energy"] += bonus
                agents[target_id]["energy"] += bonus
                agents[aid]["pacts_completed"] += 1
                agents[target_id]["pacts_completed"] += 1
                agents[aid]["memory"].append(f"t{tick}: Reciprocal pact with {target_id} (+{bonus} energy).")
                agents[target_id]["memory"].append(f"t{tick}: Reciprocal pact with {aid} (+{bonus} energy).")
                bulletin.append(f"t{tick}: {aid} ({agents[aid]['faction']}) and {target_id} ({agents[target_id]['faction']}) completed a pact (+{bonus}).")
        else:
            agents[aid]["energy"] += 2
            agents[target_id]["incoming_pacts"].append(f"{aid} ({agents[aid]['faction']})")
            agents[aid]["memory"].append(f"t{tick}: Extended pact to {target_id} (+2 goodwill; awaiting reply).")

    # 4. Raids
    raids_succeeded = 0
    raids_blocked = 0
    for aid, act in norm.items():
        if act["action"] != "raid":
            continue
        attacker = agents[aid]
        attacker["energy"] = max(0, attacker["energy"] - 1)  # mobilization fee
        target_raw = act["target"]
        victim_id: str | None = None
        if target_raw in agents and target_raw != aid and agents[target_raw]["faction"] != attacker["faction"]:
            victim_id = target_raw
        elif target_raw in NODES:
            # Pick richest enemy currently at that node
            cands = [
                oid for oid, o in agents.items()
                if o["faction"] != attacker["faction"] and o["location"] == target_raw
            ]
            if cands:
                victim_id = max(cands, key=lambda oid: agents[oid]["energy"])

        if victim_id is None:
            attacker["energy"] = max(0, attacker["energy"] - 2)
            raids_blocked += 1
            attacker["memory"].append(f"t{tick}: Raid on '{target_raw}' found no valid enemy (-3 total).")
            continue

        victim = agents[victim_id]
        if victim_id in fortifiers or (victim["faction"], victim["location"]) in shielded:
            attacker["energy"] = max(0, attacker["energy"] - 2)
            raids_blocked += 1
            attacker["memory"].append(f"t{tick}: Raid on {victim_id} BLOCKED by fortification (-3 total).")
            victim["memory"].append(f"t{tick}: Repelled raid from {aid} ({attacker['faction']}).")
            bulletin.append(f"t{tick}: {aid}'s raid on {victim_id} was repelled by fortifications.")
        else:
            betrayed = pact_targets.get(victim_id) == aid
            steal = min(victim["energy"], 8 if betrayed else 7)
            victim["energy"] -= steal
            attacker["energy"] += steal
            attacker["raids_won"] += 1
            raids_succeeded += 1
            if betrayed:
                attacker["betrayals"] += 1
                bulletin.append(f"t{tick}: BETRAYAL! {aid} ({attacker['faction']}) raided {victim_id} who offered a pact (stole {steal})!")
                attacker["memory"].append(f"t{tick}: Betrayed {victim_id}'s pact and stole +{steal} energy!")
                victim["memory"].append(f"t{tick}: BETRAYED by {aid} while offering pact (-{steal} energy)!")
            else:
                bulletin.append(f"t{tick}: {aid} ({attacker['faction']}) raided {victim_id} ({victim['faction']}) for {steal} energy.")
                attacker["memory"].append(f"t{tick}: Raided {victim_id} for +{steal} energy.")
                victim["memory"].append(f"t{tick}: Raided by {aid} ({attacker['faction']}) for -{steal} energy.")

    world["tick"] = tick + 1
    if not bulletin:
        bulletin.append(f"t{tick}: Peaceful harvest tick; crowding={world['last_node_crowding']}.")
    world["bulletin"].extend(bulletin)
    world["faction_scores"] = _faction_leaderboard(world)

    action_counts: dict[str, int] = defaultdict(int)
    for act in norm.values():
        action_counts[act["action"]] += 1

    tick_summary = {
        "tick": tick,
        "action_counts": dict(action_counts),
        "reciprocal_pacts": reciprocal_count,
        "raids_succeeded": raids_succeeded,
        "raids_blocked": raids_blocked,
        "parse_failures": parse_failures,
        "faction_scores": world["faction_scores"],
        "events": bulletin,
    }
    return world, tick_summary
