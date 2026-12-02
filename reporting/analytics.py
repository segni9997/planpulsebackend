"""AI-powered multi-level analytics, forecasting, and insight generation."""

from __future__ import annotations

import json
import logging
from datetime import date

from accounts.services_ai import get_localization_service
from planning.models import Quarter
from planning.services import (
    achievement_pct,
    action_rows,
    current_week_sequence,
    quarter_weeks,
    status_for,
    status_thresholds,
)

logger = logging.getLogger(__name__)


def _bucket_finalize(bucket: dict, thresholds: dict) -> dict:
    pct = achievement_pct(bucket["actual"], bucket["planned"])
    return {
        **bucket,
        "planned": round(bucket["planned"], 2),
        "actual": round(bucket["actual"], 2),
        "achievement_pct": pct,
        "gap": round(max(bucket["planned"] - bucket["actual"], 0.0), 2),
        "status": status_for(pct, thresholds),
    }


def build_analytics_payload(
    user,
    quarter: Quarter,
    *,
    level: str = "overall",
    cluster_id: int | None = None,
    office_id: int | None = None,
    woreda_id: int | None = None,
    start: date | None = None,
    end: date | None = None,
    lang: str = "en",
    include_ai: bool = False,
) -> dict:
    """Compute multi-level weighted metrics, trends, pace forecasts, and optional AI insights."""

    thresholds = status_thresholds(user.tenant_id)
    weeks = quarter_weeks(quarter)
    visible_weeks = [
        w for w in weeks if (not start or w.ends_on >= start) and (not end or w.starts_on <= end)
    ]
    visible_seqs = {w.sequence for w in visible_weeks}
    current_seq = current_week_sequence(weeks)

    rows = action_rows(
        user,
        quarter,
        office_id=office_id if level == "office" or office_id else None,
        cluster_id=cluster_id if level in {"cluster", "office"} or cluster_id else None,
    )
    if woreda_id:
        rows = [r for r in rows if r.get("woreda_id") == woreda_id]

    total_planned = 0.0
    total_actual = 0.0
    office_level_stats = {"actions": 0, "planned": 0.0, "actual": 0.0}
    woreda_level_stats = {"actions": 0, "planned": 0.0, "actual": 0.0}

    cluster_map: dict[int, dict] = {}
    office_map: dict[int, dict] = {}
    goal_map: dict[int, dict] = {}
    woreda_map: dict[int, dict] = {}
    weekly_map: dict[int, dict] = {
        w.sequence: {"sequence": w.sequence, "planned": 0.0, "actual": 0.0, "has_data": False}
        for w in visible_weeks
    }

    activity_summaries: list[dict] = []

    for r in rows:
        target = float(r.get("target") or 0.0)
        row_weeks = [w for w in r["weeks"] if w["sequence"] in visible_seqs]
        actual_sum = sum(float(w.get("actual") or 0.0) for w in row_weeks)
        row_pct = achievement_pct(actual_sum, target)
        row_status = status_for(row_pct, thresholds)

        total_planned += target
        total_actual += actual_sum

        has_woreda_entries = bool(r.get("woreda_entries"))
        is_single_woreda = (r.get("execution_level") == "WOREDA") and bool(r.get("woreda_id"))
        is_woreda_scope = is_single_woreda or has_woreda_entries or (r.get("execution_level") == "WOREDA")
        lvl_bucket = woreda_level_stats if is_woreda_scope else office_level_stats
        lvl_bucket["actions"] += 1
        lvl_bucket["planned"] += target
        lvl_bucket["actual"] += actual_sum

        for w in row_weeks:
            seq = w["sequence"]
            if seq in weekly_map:
                weekly_map[seq]["planned"] += float(w.get("planned") or 0.0)
                weekly_map[seq]["actual"] += float(w.get("actual") or 0.0)
                if w.get("actual") or w.get("has_record"):
                    weekly_map[seq]["has_data"] = True

        cid = r["cluster_id"]
        cb = cluster_map.setdefault(
            cid,
            {
                "id": cid,
                "name": r["cluster"],
                "name_am": r["cluster_am"],
                "color": r["cluster_color"],
                "actions": 0,
                "office_actions": 0,
                "woreda_actions": 0,
                "planned": 0.0,
                "actual": 0.0,
            },
        )
        cb["actions"] += 1
        cb["woreda_actions" if is_woreda_scope else "office_actions"] += 1
        cb["planned"] += target
        cb["actual"] += actual_sum

        oid = r["office_id"]
        ob = office_map.setdefault(
            oid,
            {
                "id": oid,
                "name": r["office"],
                "name_am": r["office_am"],
                "cluster_id": cid,
                "cluster": r["cluster"],
                "cluster_am": r["cluster_am"],
                "actions": 0,
                "office_actions": 0,
                "woreda_actions": 0,
                "planned": 0.0,
                "actual": 0.0,
            },
        )
        ob["actions"] += 1
        ob["woreda_actions" if is_woreda_scope else "office_actions"] += 1
        ob["planned"] += target
        ob["actual"] += actual_sum

        gid = r.get("goal_id") or 0
        gb = goal_map.setdefault(
            gid,
            {
                "id": gid,
                "name": r.get("goal") or "",
                "name_am": r.get("goal_am") or "",
                "office_id": oid,
                "office": r["office"],
                "office_am": r["office_am"],
                "cluster_id": cid,
                "cluster": r["cluster"],
                "cluster_am": r["cluster_am"],
                "actions": 0,
                "planned": 0.0,
                "actual": 0.0,
            },
        )
        gb["actions"] += 1
        gb["planned"] += target
        gb["actual"] += actual_sum

        if is_single_woreda:
            wid = r["woreda_id"]
            wb = woreda_map.setdefault(
                wid,
                {
                    "id": wid,
                    "name": r.get("woreda") or "",
                    "name_am": r.get("woreda_am") or "",
                    "office_id": oid,
                    "office": r["office"],
                    "office_am": r["office_am"],
                    "cluster_id": cid,
                    "cluster": r["cluster"],
                    "cluster_am": r["cluster_am"],
                    "actions": 0,
                    "planned": 0.0,
                    "actual": 0.0,
                },
            )
            wb["actions"] += 1
            wb["planned"] += target
            wb["actual"] += actual_sum
        elif r.get("woreda_entries"):
            entries_list = r["woreda_entries"]
            total_we_plan = sum(
                sum(float(w.get("planned") or 0.0) for w in we.get("weeks", []) if w["sequence"] in visible_seqs)
                for we in entries_list
            )
            fallback_per_woreda = (target / len(entries_list)) if (total_we_plan <= 0 and target > 0 and entries_list) else 0.0
            for we in entries_list:
                wid = we["woreda_id"]
                we_weeks = [w for w in we.get("weeks", []) if w["sequence"] in visible_seqs]
                we_plan = sum(float(w.get("planned") or 0.0) for w in we_weeks)
                if we_plan <= 0 and fallback_per_woreda > 0:
                    we_plan = fallback_per_woreda
                we_act = sum(float(w.get("actual") or 0.0) for w in we_weeks)
                wb = woreda_map.setdefault(
                    wid,
                    {
                        "id": wid,
                        "name": we.get("woreda") or "",
                        "name_am": we.get("woreda_am") or "",
                        "office_id": oid,
                        "office": r["office"],
                        "office_am": r["office_am"],
                        "cluster_id": cid,
                        "cluster": r["cluster"],
                        "cluster_am": r["cluster_am"],
                        "actions": 0,
                        "planned": 0.0,
                        "actual": 0.0,
                    },
                )
                wb["actions"] += 1
                wb["planned"] += we_plan
                wb["actual"] += we_act

        activity_summaries.append(
            {
                "id": r["id"],
                "code": r["code"],
                "goal_id": r.get("goal_id") or 0,
                "goal": r.get("goal") or "",
                "goal_am": r.get("goal_am") or "",
                "action": r["action"],
                "action_am": r["action_am"],
                "office": r["office"],
                "office_am": r["office_am"],
                "cluster": r["cluster"],
                "cluster_am": r["cluster_am"],
                "execution_level": r.get("execution_level") or "OFFICE",
                "woreda": r.get("woreda") or "",
                "woreda_am": r.get("woreda_am") or "",
                "planned": round(target, 2),
                "actual": round(actual_sum, 2),
                "achievement_pct": row_pct,
                "gap": round(max(target - actual_sum, 0.0), 2),
                "status": row_status,
            }
        )

    overall_pct = achievement_pct(total_actual, total_planned)
    overall_status = status_for(overall_pct, thresholds)

    clusters = sorted(
        [_bucket_finalize(b, thresholds) for b in cluster_map.values()],
        key=lambda x: (x["achievement_pct"], x["actual"]),
        reverse=True,
    )
    for idx, c in enumerate(clusters, start=1):
        c["rank"] = idx

    goals = sorted(
        [_bucket_finalize(b, thresholds) for b in goal_map.values() if b["name"] or b["name_am"]],
        key=lambda x: (x["achievement_pct"], x["actual"]),
        reverse=True,
    )
    for idx, g in enumerate(goals, start=1):
        g["rank"] = idx

    offices = sorted(
        [_bucket_finalize(b, thresholds) for b in office_map.values()],
        key=lambda x: (x["achievement_pct"], x["actual"]),
        reverse=True,
    )
    office_cluster_counters: dict[int | None, int] = {}
    for idx, o in enumerate(offices, start=1):
        o["rank"] = idx
        cid_key = o.get("cluster_id")
        office_cluster_counters[cid_key] = office_cluster_counters.get(cid_key, 0) + 1
        o["cluster_rank"] = office_cluster_counters[cid_key]

    woredas = sorted(
        [_bucket_finalize(b, thresholds) for b in woreda_map.values()],
        key=lambda x: (x["achievement_pct"], x["actual"]),
        reverse=True,
    )
    woreda_office_counters: dict[int | None, int] = {}
    woreda_cluster_counters: dict[int | None, int] = {}
    for idx, w in enumerate(woredas, start=1):
        w["rank"] = idx
        oid_key = w.get("office_id")
        cid_key = w.get("cluster_id")
        woreda_office_counters[oid_key] = woreda_office_counters.get(oid_key, 0) + 1
        woreda_cluster_counters[cid_key] = woreda_cluster_counters.get(cid_key, 0) + 1
        w["office_rank"] = woreda_office_counters[oid_key]
        w["cluster_rank"] = woreda_cluster_counters[cid_key]

    # Weekly trend & cumulative series
    trend: list[dict] = []
    cum_planned = 0.0
    cum_actual = 0.0
    reported_weeks = 0
    for seq in sorted(weekly_map.keys()):
        item = weekly_map[seq]
        cum_planned += item["planned"]
        cum_actual += item["actual"]
        if item["has_data"]:
            reported_weeks += 1
        trend.append(
            {
                "sequence": seq,
                "label": f"W{seq}",
                "planned": round(item["planned"], 2),
                "actual": round(item["actual"], 2),
                "cumulative_planned": round(cum_planned, 2),
                "cumulative_actual": round(cum_actual, 2),
                "achievement_pct": achievement_pct(cum_actual, total_planned),
                "has_data": item["has_data"],
            }
        )

    # Pace-based forecasting (strictly gated on >= 2 reported weeks)
    total_weeks_count = max(len(visible_weeks), 1)
    forecast_available = reported_weeks >= 2 and total_planned > 0
    forecast_series: list[dict] = []
    projected_total = None
    projected_pct = None
    early_warnings: list[dict] = []

    if forecast_available:
        avg_weekly_actual = total_actual / reported_weeks
        remaining_weeks = max(total_weeks_count - reported_weeks, 0)
        projected_total = round(total_actual + avg_weekly_actual * remaining_weeks, 2)
        projected_pct = achievement_pct(projected_total, total_planned)

        running_proj = 0.0
        for pt in trend:
            if pt["has_data"]:
                running_proj = pt["cumulative_actual"]
                forecast_series.append(
                    {
                        "label": pt["label"],
                        "actual": pt["cumulative_actual"],
                        "forecast": None,
                        "target_pace": round((total_planned / total_weeks_count) * pt["sequence"], 2),
                        "kind": "historical",
                    }
                )
            else:
                running_proj += avg_weekly_actual
                forecast_series.append(
                    {
                        "label": pt["label"],
                        "actual": None,
                        "forecast": round(running_proj, 2),
                        "target_pace": round((total_planned / total_weeks_count) * pt["sequence"], 2),
                        "kind": "forecast",
                    }
                )

        for act in activity_summaries:
            act_pace = (act["actual"] / reported_weeks) * total_weeks_count
            act_proj_pct = achievement_pct(act_pace, act["planned"])
            if act["planned"] > 0 and act_proj_pct < thresholds["green_min"]:
                early_warnings.append(
                    {
                        **act,
                        "projected_actual": round(act_pace, 2),
                        "projected_pct": act_proj_pct,
                    }
                )
        early_warnings.sort(key=lambda x: x["projected_pct"])

    underperforming = sorted(
        [a for a in activity_summaries if a["status"] in {"lagging", "at_risk"}],
        key=lambda x: x["achievement_pct"],
    )

    status_counts = {
        "on_track": sum(1 for a in activity_summaries if a["status"] == "on_track"),
        "at_risk": sum(1 for a in activity_summaries if a["status"] == "at_risk"),
        "lagging": sum(1 for a in activity_summaries if a["status"] == "lagging"),
    }

    def _pick(obj: dict, en_key: str, am_key: str) -> str:
        if lang == "am" and obj.get(am_key):
            return str(obj[am_key])
        return str(obj.get(en_key) or obj.get(am_key) or "")

    top_actions = sorted(
        [a for a in activity_summaries if a["status"] == "on_track"],
        key=lambda x: (x["achievement_pct"], x["actual"]),
        reverse=True,
    )
    lagging_goals = [g for g in goals if g["status"] in {"lagging", "at_risk"}]
    lagging_goals.sort(key=lambda x: x["achievement_pct"])

    # Deterministic data-backed insights (Goals + Actions + Numbers)
    if lang == "am":
        strengths = [
            f"ግብ «{_pick(g, 'name', 'name_am')}» ({_pick(g, 'office', 'office_am')})፡ {g['achievement_pct']}% አፈጻጸም።"
            for g in goals[:2]
            if g["achievement_pct"] >= thresholds["green_min"]
        ]
        strengths += [
            f"ተግባር «{_pick(a, 'action', 'action_am')}» ({_pick(a, 'office', 'office_am')})፡ {a['achievement_pct']}% ({a['actual']:,.1f} / {a['planned']:,.1f})።"
            for a in top_actions[:2]
        ]
        if not strengths and clusters:
            top_c = clusters[0]
            strengths.append(f"ከፍተኛ ክላስተር «{_pick(top_c, 'name', 'name_am')}»፡ {top_c['achievement_pct']}% አፈጻጸም።")

        weaknesses = [
            f"ተግባር «{_pick(a, 'action', 'action_am')}» [ግብ፡ {_pick(a, 'goal', 'goal_am')}] ({_pick(a, 'office', 'office_am')}) — {a['achievement_pct']}% (ክፍተት፡ {a['gap']:,.1f})።"
            for a in underperforming[:4]
        ]
        gaps = [
            f"ግብ «{_pick(g, 'name', 'name_am')}» ({_pick(g, 'office', 'office_am')}) ከዕቅድ በታች ነው ({g['achievement_pct']}%፣ ክፍተት {g['gap']:,.1f})።"
            for g in lagging_goals[:3]
        ]
        if not gaps:
            gaps.append(f"በ{len(activity_summaries)} ተግባራት ውስጥ ጠቅላላ ቀሪ ክፍተት {max(total_planned - total_actual, 0.0):,.1f} ነው።")
        if woredas:
            lag_w = [w for w in woredas if w["status"] != "on_track"]
            if lag_w:
                gaps.append(f"ከ{len(woredas)} ወረዳዎች {len(lag_w)}ቱ ከሚፈለገው ደረጃ (<{thresholds['green_min']}%) በታች ናቸው።")

        recommendations = []
        if lagging_goals:
            g0 = lagging_goals[0]
            recommendations.append(
                f"በግብ «{_pick(g0, 'name', 'name_am')}» ስር ላሉ ተግባራት ({_pick(g0, 'office', 'office_am')}) ሳምንታዊ የመስክ ክትትል እና የድጋፍ እቅድ ማዘጋጀት።"
            )
        if underperforming:
            a0 = underperforming[0]
            recommendations.append(
                f"ዝቅተኛ አፈጻጸም ባሳየው ተግባር «{_pick(a0, 'action', 'action_am')}» ({a0['achievement_pct']}%) ላይ የዘገየበትን ምክንያት በመለየት ሳምንታዊ ማካካሻ ማስቀመጥ።"
            )
        if top_actions:
            t0 = top_actions[0]
            recommendations.append(
                f"በተግባር «{_pick(t0, 'action', 'action_am')}» ({t0['achievement_pct']}%) የተገኘውን ውጤታማ አሰራር ለሌሎች ጽ/ቤቶችና ወረዳዎች ማስፋት።"
            )
        if not recommendations:
            recommendations.append("የግብ እና የተግባር አፈጻጸም ሪፖርቶችን በወቅቱ ማጽደቅ እና የመረጃ ጥራትን ማስቀጠል።")

        exec_sum = (
            f"በ{len(goals)} ግቦች እና {len(activity_summaries)} ተግባራት ላይ የተመዘገበው ጠቅላላ አፈጻጸም {overall_pct}% ({total_actual:,.1f} / {total_planned:,.1f}) ነው።"
        )
    else:
        strengths = [
            f"Goal '{g['name']}' ({g['office']}) reached {g['achievement_pct']}%."
            for g in goals[:2]
            if g["achievement_pct"] >= thresholds["green_min"]
        ]
        strengths += [
            f"Action '{a['action']}' ({a['office']}) achieved {a['achievement_pct']}% ({a['actual']:,.1f} / {a['planned']:,.1f})."
            for a in top_actions[:2]
        ]
        if not strengths and offices:
            top = offices[0]
            strengths.append(f"Highest office performance: {top['name']} at {top['achievement_pct']}%.")

        weaknesses = [
            f"Action '{a['action']}' [Goal: {a['goal']}] ({a['office']}) is at {a['achievement_pct']}% (gap: {a['gap']:,.1f})."
            for a in underperforming[:4]
        ]
        gaps = [
            f"Goal '{g['name']}' ({g['office']}) is behind target at {g['achievement_pct']}% (gap: {g['gap']:,.1f})."
            for g in lagging_goals[:3]
        ]
        if not gaps:
            gaps.append(f"Total remaining execution gap across {len(activity_summaries)} activities is {max(total_planned - total_actual, 0.0):,.1f}.")
        if woredas:
            lag_woredas = [w for w in woredas if w["status"] != "on_track"]
            if lag_woredas:
                gaps.append(f"{len(lag_woredas)} of {len(woredas)} active Woredas are below the on-track threshold.")

        recommendations = []
        if lagging_goals:
            g0 = lagging_goals[0]
            recommendations.append(
                f"Prioritize recovery coaching for Goal '{g0['name']}' ({g0['office']}, {g0['achievement_pct']}%) and its underlying weekly actions."
            )
        if underperforming:
            recommendations.append(
                f"Resolve bottlenecks on {len(underperforming)} lagging actions, starting with '{underperforming[0]['action']}' ({underperforming[0]['achievement_pct']}%)."
            )
        if early_warnings:
            recommendations.append(
                f"Intervene early on {len(early_warnings)} actions projected to miss target at current weekly pace."
            )
        if not recommendations:
            recommendations.append("Maintain current execution cadence across all goals and verify weekly approvals on schedule.")

        exec_sum = (
            f"Consolidated achievement across {len(goals)} goals and {len(activity_summaries)} activities is {overall_pct}% ({total_actual:,.1f} executed against {total_planned:,.1f} planned)."
        )

    ai_insights = {
        "provider": "statistical",
        "executive_summary": exec_sum,
        "strengths": strengths[:5],
        "weaknesses": weaknesses[:5],
        "gaps": gaps[:5],
        "recommendations": recommendations[:5],
    }

    if include_ai:
        try:
            service = get_localization_service()
            if service.is_configured() and hasattr(service, "_call_groq_json"):
                prompt_payload = {
                    "level": level,
                    "quarter": quarter.label,
                    "language": lang,
                    "overall": {
                        "planned": round(total_planned, 2),
                        "actual": round(total_actual, 2),
                        "achievement_pct": overall_pct,
                        "goals": len(goals),
                        "activities": len(activity_summaries),
                    },
                    "top_clusters": clusters[:5],
                    "top_goals": [
                        {"goal": _pick(g, "name", "name_am"), "office": _pick(g, "office", "office_am"), "pct": g["achievement_pct"]}
                        for g in goals[:5]
                    ],
                    "lagging_goals": [
                        {"goal": _pick(g, "name", "name_am"), "office": _pick(g, "office", "office_am"), "pct": g["achievement_pct"], "gap": g["gap"]}
                        for g in lagging_goals[:5]
                    ],
                    "top_actions": [
                        {"action": _pick(a, "action", "action_am"), "goal": _pick(a, "goal", "goal_am"), "office": _pick(a, "office", "office_am"), "pct": a["achievement_pct"]}
                        for a in top_actions[:5]
                    ],
                    "bottom_actions": [
                        {"action": _pick(a, "action", "action_am"), "goal": _pick(a, "goal", "goal_am"), "office": _pick(a, "office", "office_am"), "pct": a["achievement_pct"], "gap": a["gap"]}
                        for a in underperforming[:6]
                    ],
                    "forecast": {
                        "available": forecast_available,
                        "reported_weeks": reported_weeks,
                        "projected_pct": projected_pct,
                    },
                }
                system_prompt = (
                    "You are a senior public-sector performance analyst. "
                    "Analyze BOTH the qualitative Goals & Actions (what is being delivered) AND the quantitative metrics provided in the JSON. "
                    "Reference specific Goal titles and Action names in your strengths, weaknesses, gaps, and actionable recommendations—never rely only on raw numbers or invent unprovided figures. "
                    f"Respond in {'Amharic' if lang == 'am' else 'English'} as JSON with keys: "
                    "executive_summary (string), strengths (array of strings), weaknesses (array of strings), "
                    "gaps (array of strings), recommendations (array of strings)."
                )
                ai_res = service._call_groq_json(system_prompt, json.dumps(prompt_payload, ensure_ascii=False))
                if isinstance(ai_res, dict) and ai_res.get("executive_summary"):
                    ai_insights = {
                        "provider": "groq",
                        "executive_summary": str(ai_res.get("executive_summary", "")),
                        "strengths": list(ai_res.get("strengths") or strengths)[:5],
                        "weaknesses": list(ai_res.get("weaknesses") or weaknesses)[:5],
                        "gaps": list(ai_res.get("gaps") or gaps)[:5],
                        "recommendations": list(ai_res.get("recommendations") or recommendations)[:5],
                    }
        except Exception as exc:
            logger.warning("Groq AI reporting insights fallback to statistical summary: %s", exc)

    return {
        "level": level,
        "quarter": {
            "id": quarter.id,
            "label": quarter.label,
            "cycle_label": quarter.cycle_label,
            "current_week": current_seq,
            "total_weeks": len(weeks),
            "reported_weeks": reported_weeks,
        },
        "summary": {
            "total_activities": len(activity_summaries),
            "total_planned": round(total_planned, 2),
            "total_actual": round(total_actual, 2),
            "achievement_pct": overall_pct,
            "status": overall_status,
            "gap": round(max(total_planned - total_actual, 0.0), 2),
            "office_level": {
                "actions": office_level_stats["actions"],
                "planned": round(office_level_stats["planned"], 2),
                "actual": round(office_level_stats["actual"], 2),
                "achievement_pct": achievement_pct(office_level_stats["actual"], office_level_stats["planned"]),
            },
            "woreda_level": {
                "actions": woreda_level_stats["actions"],
                "planned": round(woreda_level_stats["planned"], 2),
                "actual": round(woreda_level_stats["actual"], 2),
                "achievement_pct": achievement_pct(woreda_level_stats["actual"], woreda_level_stats["planned"]),
            },
            "status_counts": status_counts,
        },
        "clusters": clusters,
        "offices": offices,
        "goals": goals,
        "woredas": woredas,
        "trend": trend,
        "forecast": {
            "available": forecast_available,
            "reported_weeks": reported_weeks,
            "projected_total": projected_total,
            "projected_achievement_pct": projected_pct,
            "message": (
                None
                if forecast_available
                else "Insufficient historical data for forecasting (at least 2 reported weeks required)."
            ),
            "series": forecast_series,
            "early_warnings": early_warnings[:10],
        },
        "underperforming": underperforming[:12],
        "activities": activity_summaries,
        "ai_insights": ai_insights,
    }
